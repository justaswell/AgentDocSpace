#!/usr/bin/env bash
# =============================================================================
# AgentDocSpace 一键部署脚本（Linux + Docker）
#
#   sudo bash deploy/oneclick.sh
#   sudo bash deploy/oneclick.sh --public-host 203.0.113.10 --mcp-port 8080
#   sudo bash deploy/oneclick.sh --check          # 只体检，不改动任何东西
#
# 做的事情：
#   1. 运行环境体检（系统/CPU/内存/磁盘/端口/网络/已有部署）
#   2. 依赖检查与安装（Docker Engine + compose 插件 + 基础工具）
#   3. 生成/复用 .env（强随机密钥；已有 .env 不覆盖）
#   4. 构建镜像 → 启动 MySQL/MinIO → 幂等建表 → 只建必要数据（租户/超管/共享区/资质库）
#   5. 启动应用 → 健康检查（后台登录 / MCP 鉴权 / 用户站点）
#   6. 初始凭据落盘（600 权限）+ 输出访问方式与运维命令
#
# 注意：脚本可重复执行。升级时复用 .env 与数据卷，只做 build + upgrade + 重启。
# =============================================================================
set -Eeuo pipefail

SELF="$(readlink -f "${BASH_SOURCE[0]}" 2>/dev/null || printf '%s' "${BASH_SOURCE[0]}")"
DEPLOY_DIR="$(cd "$(dirname "$SELF")" && pwd)"
APP_DIR="$(cd "$DEPLOY_DIR/.." && pwd)"
ENV_FILE="$DEPLOY_DIR/.env"
CRED_FILE="$DEPLOY_DIR/.deploy-credentials"
COMPOSE_FILE="$DEPLOY_DIR/docker-compose.yml"
LOG_FILE="$DEPLOY_DIR/oneclick-$(date +%Y%m%d-%H%M%S).log"

# ---------------------------- 参数默认值 ------------------------------------
MCP_PORT=""
ADMIN_PORT=""
ADMIN_HOST=""
ADMIN_BIND=""
ACCOUNT_PORT=""
PUBLIC_HOST=""
ADMIN_USER=""
ADMIN_PASSWORD=""
MCP_KEY=""
SYNC_KEY=""
TENANT_NAME=""
TENANT_ID_ARG=""
CHECK_ONLY=0
SKIP_BUILD=0
SKIP_INIT=0
WITH_VENDOR=0
RESET_ADMIN_PASSWORD=0
WITH_BACKUP_CRON=0
NO_NET_CHECK=0
ENABLE_REGISTRATION=0

# 命令行指定的 Docker 镜像加速源（可重复）
REGISTRY_MIRRORS=()

# ---------------------------- 需要 root -------------------------------------
if [[ "${EUID}" -ne 0 ]]; then
  if command -v sudo >/dev/null 2>&1; then
    exec sudo -E bash "$SELF" "$@"
  fi
  echo "需要 root 权限运行：sudo bash $SELF" >&2
  exit 1
fi

umask 077

# ---------------------------- 输出与日志 ------------------------------------
if [[ -t 1 ]]; then
  C_RED=$'\033[1;31m'; C_GRN=$'\033[1;32m'; C_YEL=$'\033[1;33m'
  C_BLU=$'\033[1;34m'; C_DIM=$'\033[2m'; C_RST=$'\033[0m'
else
  C_RED=""; C_GRN=""; C_YEL=""; C_BLU=""; C_DIM=""; C_RST=""
fi

WARN_COUNT=0
FAIL_COUNT=0

info() { printf '%s[INFO]%s %s\n' "$C_BLU" "$C_RST" "$*"; }
ok()   { printf '%s[ OK ]%s %s\n' "$C_GRN" "$C_RST" "$*"; }
warn() { printf '%s[WARN]%s %s\n' "$C_YEL" "$C_RST" "$*"; WARN_COUNT=$((WARN_COUNT + 1)); }
fail() { printf '%s[FAIL]%s %s\n' "$C_RED" "$C_RST" "$*"; FAIL_COUNT=$((FAIL_COUNT + 1)); }
die()  { printf '%s[ERROR]%s %s\n' "$C_RED" "$C_RST" "$*" >&2; exit 1; }

# 日志落盘开关：--help / --check 不写任何文件，故只在正式部署流程中打开
LOG_ACTIVE=0
trap 'ec=$?; m="第 ${LINENO} 行执行失败（退出码 ${ec}）。"; if [[ "${LOG_ACTIVE:-0}" -eq 1 ]]; then m="${m}完整日志：${LOG_FILE}"; fi; printf "\n%s[ERROR]%s %s\n" "$C_RED" "$C_RST" "$m" >&2' ERR

usage() {
  cat <<'EOF'
AgentDocSpace 一键部署（Linux + Docker）

用法:
  sudo bash deploy/oneclick.sh [选项]

选项:
  --public-host HOST        对外访问的 IP 或域名（默认自动探测公网 IP）
  --mcp-port PORT           MCP + 资源通道端口（默认 54930；冲突时手动指定）
  --admin-port PORT         管理后台端口（默认 54932）
  --admin-host HOST         管理后台绑定地址（默认 127.0.0.1；公网直连设 0.0.0.0）
  --account-port PORT       普通用户站点端口（默认 54933）
  --admin-user NAME         初始超管用户名（默认 ry19）
  --admin-password PASS     初始超管密码（默认自动生成；显式传入时同步重置已存在超管的密码）
  --tenant-name NAME        租户名称（默认 默认企业）
  --tenant-id ID            复用已有租户（多租户库升级时必须指定）
  --reset-admin-password    超管已存在时，用当前 .env 中的密码重置（慎用）
  --with-vendor             同时创建厂商账号（默认不创建）
  --enable-registration     开放普通用户自助注册（写 DOCSPACE_ACCOUNT_REGISTRATION_ENABLED=true，
                            注册后仍需后台「用户管理 → 注册审核」批准）
  --with-backup-cron        安装每日 03:00 备份定时任务（备份到 deploy/backups）
  --skip-build              跳过镜像构建（使用已有镜像，仅适用于升级/重启）
  --skip-init               跳过数据初始化（只建表，不建租户/超管）
  --no-network-check        跳过外网连通性检查（离线/内网镜像源场景）
  --registry-mirror URL     Docker 镜像加速源（可重复；不传则直连不可达时自动挑选）
  --check                   只做环境与依赖体检，不安装、不写文件、不启动
  -h, --help                显示帮助

示例:
  sudo bash deploy/oneclick.sh --public-host 203.0.113.10 --mcp-port 8080 --account-port 8081
  sudo bash deploy/oneclick.sh --check

说明:
  - 首次部署会生成 deploy/.env 与 deploy/.deploy-credentials（均 600 权限）；
    .env 里的 DOCSPACE_CREDENTIAL_ENCRYPTION_KEY 丢失后无法解密数据库中的 MCP 密钥，
    请务必单独备份。
  - 管理后台默认只监听 127.0.0.1，公网访问请用 SSH 隧道（脚本会打印命令）。
  - 三个端口也可直接写在 deploy/.env（DOCSPACE_PORT / DOCSPACE_ADMIN_PORT=绑定地址:端口 /
    DOCSPACE_ACCOUNT_PORT），重跑脚本会原样保留；命令行参数优先于 .env。
EOF
}

need_val() {
  [[ $# -ge 2 && -n "${2:-}" ]] || die "参数 $1 缺少取值（用 --help 查看用法）"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --public-host)     need_val "$@"; PUBLIC_HOST="$2"; shift 2 ;;
    --mcp-port)        need_val "$@"; MCP_PORT="$2"; shift 2 ;;
    --admin-port)      need_val "$@"; ADMIN_PORT="$2"; shift 2 ;;
    --admin-host)      need_val "$@"; ADMIN_HOST="$2"; shift 2 ;;
    --account-port)    need_val "$@"; ACCOUNT_PORT="$2"; shift 2 ;;
    --admin-user)      need_val "$@"; ADMIN_USER="$2"; shift 2 ;;
    --admin-password)  need_val "$@"; ADMIN_PASSWORD="$2"; RESET_ADMIN_PASSWORD=1; shift 2 ;;
    --tenant-name)     need_val "$@"; TENANT_NAME="$2"; shift 2 ;;
    --tenant-id)       need_val "$@"; TENANT_ID_ARG="$2"; shift 2 ;;
    --reset-admin-password) RESET_ADMIN_PASSWORD=1; shift ;;
    --with-vendor)     WITH_VENDOR=1; shift ;;
    --enable-registration) ENABLE_REGISTRATION=1; shift ;;
    --with-backup-cron) WITH_BACKUP_CRON=1; shift ;;
    --skip-build)      SKIP_BUILD=1; shift ;;
    --skip-init)       SKIP_INIT=1; shift ;;
    --no-network-check) NO_NET_CHECK=1; shift ;;
    --registry-mirror) need_val "$@"; REGISTRY_MIRRORS+=("$2"); shift 2 ;;
    --check)           CHECK_ONLY=1; shift ;;
    -h|--help)         usage; exit 0 ;;
    *) die "未知参数：$1（用 --help 查看用法）" ;;
  esac
done

for p in "$MCP_PORT" "$ADMIN_PORT" "$ACCOUNT_PORT"; do
  if [[ -n "$p" && ! "$p" =~ ^[0-9]+$ ]]; then
    die "端口必须是数字：$p"
  fi
  if [[ -n "$p" ]] && (( p < 1 || p > 65535 )); then
    die "端口超出范围 1-65535：$p"
  fi
done

# --help 在解析阶段已直接退出；--check 承诺「不写文件」，因此两者都不落盘
if [[ "$CHECK_ONLY" -ne 1 ]]; then
  exec > >(tee -a "$LOG_FILE") 2>&1
  LOG_ACTIVE=1
fi

# 体检前先把端口补成最终值（命令行 > .env > 默认），否则 check_ports 拿不到值
load_ports_from_env() {
  local cur
  if [[ -z "$MCP_PORT" ]]; then
    MCP_PORT="$(env_get DOCSPACE_PORT)"; MCP_PORT="${MCP_PORT:-54930}"
  fi

  # 管理后台：端口与绑定地址分开处理，避免把 .env 里配的 0.0.0.0 覆盖回 127.0.0.1
  # 优先级：命令行 --admin-host > .env 中已有的 host > 默认 127.0.0.1
  cur="$(env_get DOCSPACE_ADMIN_PORT)"
  if [[ -z "$ADMIN_HOST" && -n "$cur" && "$cur" == *:* ]]; then
    ADMIN_HOST="${cur%%:*}"
  fi
  ADMIN_HOST="${ADMIN_HOST:-127.0.0.1}"
  if [[ -z "$ADMIN_PORT" ]]; then
    ADMIN_PORT="${cur##*:}"
    ADMIN_PORT="${ADMIN_PORT:-54932}"
  fi
  ADMIN_BIND="${ADMIN_HOST}:${ADMIN_PORT}"

  if [[ -z "$ACCOUNT_PORT" ]]; then
    ACCOUNT_PORT="$(env_get DOCSPACE_ACCOUNT_PORT)"; ACCOUNT_PORT="${ACCOUNT_PORT:-54933}"
  fi
}
if [[ -n "$PUBLIC_HOST" && ! "$PUBLIC_HOST" =~ ^[A-Za-z0-9._-]+$ ]]; then
  die "公网地址只支持 IPv4 或域名（不要带 http:// 和端口）：$PUBLIC_HOST"
fi

# ---------------------------- 工具函数 --------------------------------------
env_get() {
  [[ -f "$ENV_FILE" ]] || { printf ''; return 0; }
  awk -v k="$1" 'index($0, k "=") == 1 { v = substr($0, length(k) + 2) } END { printf "%s", v }' "$ENV_FILE"
}

env_set() {
  local key="$1" val="$2" tmp
  tmp="$(mktemp)"
  if [[ -f "$ENV_FILE" ]]; then
    awk -v k="$key" 'index($0, k "=") != 1' "$ENV_FILE" >"$tmp"
  fi
  printf '%s=%s\n' "$key" "$val" >>"$tmp"
  cat "$tmp" >"$ENV_FILE"
  rm -f "$tmp"
  chmod 600 "$ENV_FILE"
}

gen_hex()      { openssl rand -hex "${1:-24}"; }
gen_fernet()   { openssl rand -base64 32 | tr -d '\n' | tr '+/' '-_'; }
gen_password() { printf 'Ds%s' "$(openssl rand -hex 8)"; }

# 取 HTTP 状态码。注意：curl 连接失败时 -w 本身会输出 000，
# 因此不能再追加 printf，否则会拼成 000000 让判断全部失效。
http_code() {
  local out
  out="$(curl -sS -o /dev/null -m 8 -w '%{http_code}' "$1" 2>/dev/null || true)"
  if [[ "$out" =~ ^[1-5][0-9][0-9]$ ]]; then printf '%s' "$out"; else printf '000'; fi
}

# 带参数的 POST 状态码：http_code_post <url> <超时秒> [curl 参数...]
http_code_post() {
  local url="$1" timeout="$2" out
  shift 2
  out="$(curl -sS -o /dev/null -m "$timeout" -w '%{http_code}' -X POST "$url" "$@" 2>/dev/null || true)"
  if [[ "$out" =~ ^[1-5][0-9][0-9]$ ]]; then printf '%s' "$out"; else printf '000'; fi
}

port_listening() {
  ss -H -ltn "sport = :$1" 2>/dev/null | grep -q .
}

port_is_ours() {
  [[ -f "$COMPOSE_FILE" ]] || return 1
  (cd "$DEPLOY_DIR" && docker compose ps --format '{{.Ports}}' 2>/dev/null) | grep -q ":$1->"
}

wait_health() {
  local services=("$@") i id status all
  for ((i = 1; i <= 90; i++)); do
    all=1
    for id in $(cd "$DEPLOY_DIR" && docker compose ps -q "${services[@]}" 2>/dev/null); do
      status="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$id" 2>/dev/null || echo unknown)"
      if [[ "$status" != "healthy" && "$status" != "running" ]]; then
        all=0
      fi
    done
    if [[ "$all" -eq 1 ]]; then
      return 0
    fi
    sleep 2
  done
  return 1
}

wait_http() {
  local url="$1" expect="$2" tries="${3:-60}" i code
  for ((i = 1; i <= tries; i++)); do
    code="$(http_code "$url")"
    if [[ "$code" == "$expect" ]]; then
      return 0
    fi
    sleep 2
  done
  return 1
}

detect_public_ip() {
  local ip url
  for url in https://api.ipify.org https://ifconfig.me/ip https://ipinfo.io/ip; do
    ip="$(curl -fsS -m 5 "$url" 2>/dev/null | tr -d '[:space:]' || true)"
    if [[ "$ip" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]]; then
      printf '%s' "$ip"
      return 0
    fi
  done
  return 1
}

validate_admin_password() {
  local pw="$1" low w
  if (( ${#pw} < 10 )); then
    die "超管密码至少 10 位"
  fi
  if [[ ! "$pw" =~ [A-Za-z] || ! "$pw" =~ [0-9] ]]; then
    die "超管密码需同时包含字母与数字"
  fi
  if [[ ! "$pw" =~ ^[A-Za-z0-9!@%^*._+-]+$ ]]; then
    die "超管密码只允许字母、数字和 !@%^*._+-（避免破坏 .env / compose 解析）"
  fi
  low="${pw,,}"
  for w in admin123 vendor123 legal123 tech123 docspace 123456 password qwerty abc123 admin root; do
    if [[ "$low" == *"$w"* ]]; then
      die "超管密码命中弱口令片段：$w"
    fi
  done
}

# ---------------------------- 体检 ------------------------------------------
check_os() {
  if [[ -r /etc/os-release ]]; then
    # shellcheck disable=SC1091
    . /etc/os-release
    OS_ID="${ID:-unknown}"
    OS_CODENAME="${VERSION_CODENAME:-}"
    case "$OS_ID" in
      ubuntu|debian) ok "操作系统：${PRETTY_NAME:-$OS_ID}" ;;
      *) warn "操作系统 ${PRETTY_NAME:-$OS_ID} 未经验证（脚本按 Ubuntu/Debian 编写）" ;;
    esac
  else
    fail "无法识别系统（缺少 /etc/os-release）"
    OS_ID="unknown"; OS_CODENAME=""
  fi
}

check_arch() {
  local arch
  arch="$(uname -m)"
  case "$arch" in
    x86_64|amd64|aarch64|arm64) ok "CPU 架构：$arch" ;;
    *) fail "不支持的 CPU 架构：$arch（仅支持 x86_64 / aarch64）" ;;
  esac
}

check_resources() {
  local mem_kb cpu avail_kb docker_root

  cpu="$(nproc 2>/dev/null || echo 1)"
  if (( cpu < 2 )); then
    warn "CPU 仅 ${cpu} 核：LibreOffice 转换与 OCR 会较慢，建议 ≥2 核"
  else
    ok "CPU：${cpu} 核"
  fi

  mem_kb="$(awk '/^MemTotal:/{print $2}' /proc/meminfo 2>/dev/null || echo 0)"
  if (( mem_kb < 2 * 1024 * 1024 )); then
    fail "内存不足 2GB（当前 $((mem_kb / 1024))MB），无法稳定运行"
  elif (( mem_kb < 4 * 1024 * 1024 )); then
    warn "内存 $((mem_kb / 1024 / 1024))GB：建议 ≥4GB，LibreOffice/OCR 峰值较高"
  else
    ok "内存：$((mem_kb / 1024 / 1024))GB"
  fi

  docker_root="/var/lib/docker"
  if command -v docker >/dev/null 2>&1; then
    docker_root="$(docker info -f '{{.DockerRootDir}}' 2>/dev/null || echo /var/lib/docker)"
  fi
  if [[ ! -d "$docker_root" ]]; then
    docker_root="/"
  fi
  avail_kb="$(df -Pk "$docker_root" 2>/dev/null | awk 'NR==2{print $4}')"
  avail_kb="${avail_kb:-0}"
  if (( avail_kb < 10 * 1024 * 1024 )); then
    fail "磁盘可用空间不足 10GB（${docker_root} 当前 $((avail_kb / 1024 / 1024))GB）"
  elif (( avail_kb < 20 * 1024 * 1024 )); then
    warn "磁盘可用 $((avail_kb / 1024 / 1024))GB：镜像 + 数据建议预留 ≥20GB"
  else
    ok "磁盘可用：$((avail_kb / 1024 / 1024))GB（$docker_root）"
  fi
}

check_repo_files() {
  local missing=0 f
  for f in \
    "$COMPOSE_FILE" \
    "$DEPLOY_DIR/Dockerfile" \
    "$DEPLOY_DIR/nginx.conf" \
    "$DEPLOY_DIR/entrypoint.sh" \
    "$APP_DIR/requirements.txt" \
    "$APP_DIR/src/docspace/main.py" \
    "$APP_DIR/scripts/bootstrap.py" \
    "$APP_DIR/web/package.json"; do
    if [[ ! -f "$f" ]]; then
      fail "缺少文件：$f"
      missing=1
    fi
  done
  if [[ "$missing" -eq 0 ]]; then
    ok "项目文件完整（deploy + src + scripts + web）"
  fi
}

check_commands() {
  local c missing=0
  for c in curl openssl ss awk sed grep tee; do
    if ! command -v "$c" >/dev/null 2>&1; then
      if [[ "$c" == "ss" ]]; then
        fail "缺少命令：ss（安装 iproute2）"
      else
        fail "缺少命令：$c"
      fi
      missing=1
    fi
  done
  if [[ "$missing" -eq 0 ]]; then
    ok "基础命令齐全（curl/openssl/ss/awk/sed/grep）"
  fi
}

check_systemd() {
  if [[ -d /run/systemd/system ]]; then
    ok "systemd 可用"
  else
    warn "未检测到 systemd：Docker 可能无法设为开机自启（WSL/容器内调试可忽略）"
  fi
}

check_docker() {
  if ! command -v docker >/dev/null 2>&1; then
    fail "未安装 Docker Engine"
    return
  fi

  local ver driver
  ver="$(docker --version 2>/dev/null || true)"
  ok "Docker：${ver:-未知版本}"

  if ! docker compose version >/dev/null 2>&1; then
    fail "缺少 docker compose 插件（docker-compose-plugin）"
  else
    ok "Compose：$(docker compose version --short 2>/dev/null || docker compose version 2>/dev/null | head -n1)"
  fi

  if ! docker info >/dev/null 2>&1; then
    fail "Docker 守护进程不可用（systemctl status docker / 检查权限）"
    return
  fi
  ok "Docker 守护进程正常"

  driver="$(docker info -f '{{.Driver}}' 2>/dev/null || true)"
  if [[ "$driver" == "vfs" ]]; then
    warn "Docker 存储驱动为 vfs：磁盘占用大且慢，建议使用 overlay2"
  fi
}

check_ports() {
  local name port
  local -a names=("MCP/资源通道" "管理后台" "用户站点")
  local -a ports=("$MCP_PORT" "$ADMIN_PORT" "$ACCOUNT_PORT")

  if [[ "${ports[0]}" == "${ports[1]}" || "${ports[0]}" == "${ports[2]}" || "${ports[1]}" == "${ports[2]}" ]]; then
    fail "三个端口不能重复：$MCP_PORT / $ADMIN_PORT / $ACCOUNT_PORT"
    return
  fi

  for i in 0 1 2; do
    name="${names[$i]}"; port="${ports[$i]}"
    if port_listening "$port"; then
      if port_is_ours "$port"; then
        ok "端口 $port（$name）：由当前 compose 项目占用，视为升级重启"
      else
        fail "端口 $port（$name）已被其他进程占用，请用 --mcp-port/--admin-port/--account-port 换端口"
        printf '      占用情况：\n'
        ss -H -ltnp "sport = :$port" 2>/dev/null | sed 's/^/        /' || true
      fi
    else
      ok "端口 $port（$name）可用"
    fi
  done
}

check_network() {
  if [[ "$NO_NET_CHECK" -eq 1 ]]; then
    warn "已跳过外网连通性检查"
    return
  fi
  local hub pypi npm
  hub="$(http_code https://registry-1.docker.io/v2/)"
  pypi="$(http_code https://pypi.tuna.tsinghua.edu.cn/simple/)"
  npm="$(http_code https://registry.npmmirror.com/)"

  if [[ "$hub" == "200" || "$hub" == "401" ]]; then
    ok "镜像仓库可达（Docker Hub）"
  else
    warn "Docker Hub 直连不可达（HTTP $hub）：稍后会自动配置镜像加速源；如仍失败请用 --registry-mirror 指定"
  fi
  if [[ "$pypi" == "200" || "$pypi" == "301" || "$pypi" == "302" ]]; then
    ok "Python 镜像源可达（清华）"
  else
    warn "Python 镜像源不可达（HTTP $pypi）：pip 安装可能失败"
  fi
  if [[ "$npm" == "200" || "$npm" == "301" || "$npm" == "302" ]]; then
    ok "npm 镜像源可达（npmmirror）"
  else
    warn "npm 镜像源不可达（HTTP $npm）：前端构建可能失败"
  fi

  if [[ "$hub" != "200" && "$hub" != "401" && "$pypi" != "200" && "$pypi" != "301" && "$pypi" != "302" ]]; then
    fail "外网基本不可达：无法拉取镜像与依赖，请先配置网络/镜像源"
  fi
}

# ---------------------------- .env 断链恢复 --------------------------------
# 场景：部署目录的 .env 被误删（常见于 git clean -xdf，.env 在 .gitignore 里），
# 但容器仍在运行。此时若按「首次部署」走，会重新生成数据库口令与加密主密钥
# —— 前者让新容器连不上旧数据卷，后者让库里所有 MCP Key/同步密钥永久解不开。
# 所以这里反过来：从容器自身的环境变量重建 .env，保证与数据卷严格配套。
_compose_svc() {
  docker ps -a --format '{{.Names}}	{{.Label "com.docker.compose.service"}}' 2>/dev/null \
    | awk -F'\t' -v s="$1" '$2==s {print $1; exit}'
}

_container_env() {
  docker inspect "$1" --format '{{range .Config.Env}}{{println .}}{{end}}' 2>/dev/null \
    | awk -F= -v k="$2" '$1==k {sub("^" k "=", ""); print; exit}'
}

recover_env_from_containers() {
  [[ -f "$ENV_FILE" ]] && return 0
  # 体检模式只读，不写任何文件
  [[ "$CHECK_ONLY" -eq 1 ]] && return 0
  command -v docker >/dev/null 2>&1 || return 0
  docker info >/dev/null 2>&1 || return 0

  local cs ms ns
  cs="$(_compose_svc docspace)"
  ms="$(_compose_svc mysql)"
  ns="$(_compose_svc minio)"
  [[ -n "$cs" && -n "$ms" && -n "$ns" ]] || return 0

  local enc secret
  enc="$(_container_env "$cs" DOCSPACE_CREDENTIAL_ENCRYPTION_KEY)"
  secret="$(_container_env "$cs" DOCSPACE_ADMIN_SECRET)"
  if [[ -z "$enc" || -z "$secret" ]]; then
    warn "未找到 .env，但存在本项目容器：$cs"
    warn "容器内缺少 DOCSPACE_CREDENTIAL_ENCRYPTION_KEY 或 DOCSPACE_ADMIN_SECRET，无法自动恢复"
    warn "继续会生成全新密钥：旧数据库认证失败，库内 MCP Key 与同步密钥永久不可解"
    die "已中止。请先找回旧 .env（含加密主密钥）后重跑；确认要丢弃旧数据请手工移走旧数据卷"
  fi

  warn "未找到 .env，但检测到本项目容器：$cs"
  info "从容器环境变量重建 .env（数据库/对象存储口令与加密主密钥原样继承，不重新生成）"

  local db_root db_pass db_name db_user m_user m_pass img
  db_root="$(_container_env "$ms" MYSQL_ROOT_PASSWORD)"
  db_pass="$(_container_env "$ms" MYSQL_PASSWORD)"
  db_name="$(_container_env "$ms" MYSQL_DATABASE)"; db_name="${db_name:-docspace}"
  db_user="$(_container_env "$ms" MYSQL_USER)";     db_user="${db_user:-docspace}"
  m_user="$(_container_env "$ns" MINIO_ROOT_USER)"; m_user="${m_user:-docspace}"
  m_pass="$(_container_env "$ns" MINIO_ROOT_PASSWORD)"
  img="$(docker inspect "$ns" --format '{{.Config.Image}}' 2>/dev/null)"
  img="${img:-pgsty/silo:RELEASE.2026-09-16T00-00-00Z}"

  if [[ -z "$db_root" || -z "$db_pass" || -z "$m_pass" ]]; then
    die "容器内缺少数据库或对象存储口令，无法恢复 .env"
  fi

  local p_mcp p_admin p_acc raw
  raw="$(docker port "$cs" 8081 2>/dev/null | head -1)"
  p_admin="${raw:-127.0.0.1:54932}"
  p_mcp="$(docker port "$cs" 80 2>/dev/null | head -1 | sed 's/.*://')";   p_mcp="${p_mcp:-54930}"
  p_acc="$(docker port "$cs" 8082 2>/dev/null | head -1 | sed 's/.*://')"; p_acc="${p_acc:-54933}"

  local project
  project="$(docker inspect "$cs" --format '{{index .Config.Labels "com.docker.compose.project"}}' 2>/dev/null)"
  project="${project:-${COMPOSE_PROJECT_NAME:-agentdocspace-deploy}}"

  umask 077
  cat >"$ENV_FILE" <<ENVEOF
# 由 oneclick.sh 于 $(date '+%F %T') 从运行中的容器恢复（原 .env 丢失）
# 本文件与现有数据卷严格配套，重建后不要再让脚本重新生成密钥
DOCSPACE_ENV=production

MYSQL_ROOT_PASSWORD=$db_root
MYSQL_DATABASE=$db_name
MYSQL_USER=$db_user
MYSQL_PASSWORD=$db_pass

MINIO_ROOT_USER=$m_user
MINIO_ROOT_PASSWORD=$m_pass
MINIO_IMAGE=$img

DOCSPACE_ADMIN_SECRET=$secret
DOCSPACE_CREDENTIAL_ENCRYPTION_KEY=$enc

COMPOSE_PROJECT_NAME=$project
DOCSPACE_PORT=$p_mcp
DOCSPACE_ADMIN_PORT=$p_admin
DOCSPACE_ACCOUNT_PORT=$p_acc

DOCSPACE_ACCOUNT_TENANT_ID=$(_container_env "$cs" DOCSPACE_ACCOUNT_TENANT_ID)
DOCSPACE_ACCOUNT_PUBLIC_URL=$(_container_env "$cs" DOCSPACE_ACCOUNT_PUBLIC_URL)
DOCSPACE_MCP_PUBLIC_URL=$(_container_env "$cs" DOCSPACE_MCP_PUBLIC_URL)
DOCSPACE_PUBLIC_BASE_URL=$(_container_env "$cs" DOCSPACE_PUBLIC_BASE_URL)
DOCSPACE_ACCOUNT_REGISTRATION_ENABLED=$(_container_env "$cs" DOCSPACE_ACCOUNT_REGISTRATION_ENABLED)
DOCSPACE_VENDOR_FULL_ACCESS=$(_container_env "$cs" DOCSPACE_VENDOR_FULL_ACCESS)
DOCSPACE_MAX_UPLOAD_MB=$(_container_env "$cs" DOCSPACE_MAX_UPLOAD_MB)
DOCSPACE_BACKGROUND_JOBS=$(_container_env "$cs" DOCSPACE_BACKGROUND_JOBS)
DOCSPACE_ID_NODE_ID=$(_container_env "$cs" DOCSPACE_ID_NODE_ID)
DOCSPACE_KNOWLEDGE_BASE_SYNC_MAX_FILES=$(_container_env "$cs" DOCSPACE_KNOWLEDGE_BASE_SYNC_MAX_FILES)
DOCSPACE_KNOWLEDGE_BASE_SYNC_MAX_BATCH_MB=$(_container_env "$cs" DOCSPACE_KNOWLEDGE_BASE_SYNC_MAX_BATCH_MB)
DOCSPACE_VISION_BASE_URL=$(_container_env "$cs" DOCSPACE_VISION_BASE_URL)
DOCSPACE_VISION_API_KEY=$(_container_env "$cs" DOCSPACE_VISION_API_KEY)
DOCSPACE_VISION_MODEL=$(_container_env "$cs" DOCSPACE_VISION_MODEL)
DOCSPACE_SEED_ADMIN_USERNAME=$(_container_env "$cs" DOCSPACE_SEED_ADMIN_USERNAME)
DOCSPACE_SEED_ADMIN_PASSWORD=$(_container_env "$cs" DOCSPACE_SEED_ADMIN_PASSWORD)
DOCSPACE_SEED_VENDOR_USERNAME=$(_container_env "$cs" DOCSPACE_SEED_VENDOR_USERNAME)
DOCSPACE_SEED_VENDOR_PASSWORD=$(_container_env "$cs" DOCSPACE_SEED_VENDOR_PASSWORD)
DOCSPACE_BOOTSTRAP_TENANT_NAME=$(_container_env "$cs" DOCSPACE_BOOTSTRAP_TENANT_NAME)
TZ=$(_container_env "$cs" TZ)
ENVEOF
  chmod 600 "$ENV_FILE"
  umask 022
  ok "已重建 $ENV_FILE（600）"

  # 存量升级前先停应用：m20 会重写主键，运行中的旧进程读到不一致数据
  # 直接用容器名停，不依赖 compose 项目名（此时 COMPOSE_PROJECT_NAME 还没 export）
  if [[ -n "$(docker ps -q --filter "name=^${cs}$" 2>/dev/null)" ]]; then
    info "停止旧应用容器（升级期间不对外服务），稍后由脚本重新拉起"
    docker stop "$cs" >/dev/null 2>&1 || true
  fi
}

check_existing_deployment() {
  if [[ -f "$ENV_FILE" ]]; then
    local perm fstype
    perm="$(stat -c '%a' "$ENV_FILE" 2>/dev/null || echo '?')"
    fstype="$(stat -f -c '%T' "$ENV_FILE" 2>/dev/null || echo unknown)"
    info "检测到已有 .env（权限 $perm）：将复用密钥与数据卷，按升级模式执行"
    # WSL 的 /mnt/*（v9fs/drvfs）与 9p 共享目录不支持 Unix 权限，chmod 不生效，避免误报
    if [[ "$perm" != "600" && "$fstype" != "v9fs" && "$fstype" != "drvfs" \
          && "$fstype" != "9p" && "$fstype" != "msdos" ]]; then
      warn ".env 权限为 $perm，建议 chmod 600 $ENV_FILE"
    fi
    local k missing=0
    for k in MYSQL_ROOT_PASSWORD MYSQL_PASSWORD MINIO_ROOT_PASSWORD \
             DOCSPACE_ADMIN_SECRET DOCSPACE_CREDENTIAL_ENCRYPTION_KEY \
             DOCSPACE_PORT DOCSPACE_ADMIN_PORT DOCSPACE_ACCOUNT_PORT \
             DOCSPACE_ACCOUNT_TENANT_ID DOCSPACE_ACCOUNT_PUBLIC_URL \
             DOCSPACE_MCP_PUBLIC_URL DOCSPACE_PUBLIC_BASE_URL; do
      if [[ -z "$(env_get "$k")" ]]; then
        warn ".env 缺少或为空：$k（脚本运行时会补全）"
        missing=1
      fi
    done
    if [[ "$missing" -eq 0 ]]; then
      ok ".env 必需键齐全"
    fi
  else
    local existing_svc=""
    if command -v docker >/dev/null 2>&1; then
      existing_svc="$(_compose_svc docspace 2>/dev/null || true)"
    fi
    if [[ -n "$existing_svc" ]]; then
      info "未检测到 .env，但存在本项目容器：$existing_svc"
      info "正式运行时会从容器环境变量自动重建 .env（数据库口令与加密主密钥原样继承，不会重新生成）"
    else
      info "未检测到 .env：将按首次部署生成随机密钥"
    fi
  fi
}

run_checks() {
  info "===== 运行环境与依赖体检 ====="
  check_os
  check_arch
  check_resources
  check_systemd
  check_repo_files
  check_commands
  check_docker
  check_ports
  check_network
  check_existing_deployment
}

# ---------------------------- 安装依赖 --------------------------------------
install_base_packages() {
  # 只补齐缺失的命令；齐全则直接跳过。
  # 这样在非 Debian 系（CentOS/RHEL/openEuler 等）上，只要命令已存在就不会去调不存在的包管理器。
  local need=()
  command -v curl    >/dev/null 2>&1 || need+=(curl)
  command -v openssl >/dev/null 2>&1 || need+=(openssl)
  command -v ss      >/dev/null 2>&1 || need+=(ss)
  if [[ ${#need[@]} -eq 0 ]]; then
    ok "基础依赖齐全（curl/openssl/ss），跳过安装"
    return 0
  fi

  info "安装基础依赖（缺少：${need[*]}）..."
  if command -v apt-get >/dev/null 2>&1; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq || die "apt-get update 失败"
    apt-get install -y -qq ca-certificates curl gnupg lsb-release openssl iproute2 >/dev/null \
      || die "基础依赖安装失败"
  elif command -v dnf >/dev/null 2>&1; then
    dnf install -y ca-certificates curl gnupg2 openssl iproute >/dev/null \
      || die "基础依赖安装失败（dnf），请手动安装：${need[*]}"
  elif command -v yum >/dev/null 2>&1; then
    yum install -y ca-certificates curl gnupg2 openssl iproute >/dev/null \
      || die "基础依赖安装失败（yum），请手动安装：${need[*]}"
  else
    die "无法识别包管理器（apt-get/dnf/yum 均不可用），请手动安装：${need[*]}"
  fi
  ok "基础依赖就绪"
}

install_docker() {
  if command -v docker >/dev/null 2>&1 \
     && docker compose version >/dev/null 2>&1 \
     && docker info >/dev/null 2>&1; then
    return 0
  fi

  info "安装 Docker Engine + compose 插件..."
  # apt 的校验进程以 _apt 用户运行，keyring 与源列表必须全局可读。
  # 脚本全局 umask 077 会把它们建成 600，导致 apt 报 NO_PUBKEY（已实测复现），
  # 因此这里临时改用 022，结束后恢复。
  local old_umask
  old_umask="$(umask)"
  umask 022
  install -m 0755 -d /etc/apt/keyrings
  rm -f /etc/apt/keyrings/docker.gpg

  local repo gpg_url
  case "${OS_ID:-}" in
    ubuntu|debian) ;;
    *) die "仅支持 Ubuntu/Debian 自动安装 Docker（当前 ${OS_ID:-unknown}），请手动安装后重跑" ;;
  esac

  repo="https://mirrors.tuna.tsinghua.edu.cn/docker-ce/linux/${OS_ID}"
  gpg_url="${repo}/gpg"
  if ! curl -fsSL "$gpg_url" | gpg --dearmor -o /etc/apt/keyrings/docker.gpg 2>/dev/null; then
    warn "清华 Docker 源不可用，回退官方源"
    repo="https://download.docker.com/linux/${OS_ID}"
    gpg_url="${repo}/gpg"
    curl -fsSL "$gpg_url" | gpg --dearmor -o /etc/apt/keyrings/docker.gpg \
      || die "Docker GPG 密钥下载失败"
  fi

  printf 'deb [arch=%s signed-by=/etc/apt/keyrings/docker.gpg] %s %s stable\n' \
    "$(dpkg --print-architecture)" "$repo" "${OS_CODENAME}" \
    >/etc/apt/sources.list.d/docker.list

  # 双保险：即使 umask 未生效也要可读（存量部署可能已有 600 的旧文件）
  chmod 644 /etc/apt/keyrings/docker.gpg /etc/apt/sources.list.d/docker.list 2>/dev/null || true

  if ! apt-get update -qq; then
    # 不把坏源留在系统里，否则后续所有 apt 操作都会被它卡住
    rm -f /etc/apt/sources.list.d/docker.list /etc/apt/keyrings/docker.gpg
    umask "$old_umask"
    die "Docker 软件源更新失败（已清理坏源）。请检查网络或手动配置 apt 源后重跑"
  fi
  apt-get install -y -qq docker-ce docker-ce-cli containerd.io \
    docker-buildx-plugin docker-compose-plugin >/dev/null \
    || { umask "$old_umask"; die "Docker 安装失败（可查看 /var/log/apt/term.log）"; }
  umask "$old_umask"

  if command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]; then
    systemctl enable --now docker >/dev/null 2>&1 || true
  elif command -v service >/dev/null 2>&1; then
    service docker start >/dev/null 2>&1 || true
  fi

  local i
  for ((i = 1; i <= 30; i++)); do
    if docker info >/dev/null 2>&1; then
      break
    fi
    sleep 2
  done
  docker info >/dev/null 2>&1 || die "Docker 守护进程未就绪，请检查：systemctl status docker"
  ok "Docker 安装完成：$(docker --version 2>/dev/null)"
}

# ---------------------------- 镜像加速 --------------------------------------
DAEMON_JSON=/etc/docker/daemon.json

restart_docker() {
  if [[ -d /run/systemd/system ]] && command -v systemctl >/dev/null 2>&1; then
    systemctl restart docker >/dev/null 2>&1 || true
  elif command -v service >/dev/null 2>&1; then
    service docker restart >/dev/null 2>&1 || true
  fi
  local i
  for ((i = 1; i <= 20; i++)); do
    if docker info >/dev/null 2>&1; then
      return 0
    fi
    sleep 2
  done
  return 1
}

# 国内服务器普遍拉不到 Docker Hub：直连不可达时自动配置 registry-mirrors。
# 写坏 daemon.json 会把宿主机 Docker 弄挂，所以先备份、失败自动回滚。
configure_registry_mirror() {
  local hub mirror out backup="" need=0 m
  local -a chosen=() candidates=()

  if [[ ${#REGISTRY_MIRRORS[@]} -gt 0 ]]; then
    chosen=("${REGISTRY_MIRRORS[@]}")
    info "使用命令行指定的镜像加速源：${chosen[*]}"
  else
    hub="$(http_code https://registry-1.docker.io/v2/)"
    if [[ "$hub" == "200" || "$hub" == "401" ]]; then
      info "Docker Hub 直连可用（HTTP $hub），跳过镜像加速配置"
      return 0
    fi
    warn "Docker Hub 直连不可达（HTTP $hub），尝试自动选择国内镜像源"
    candidates=(
      https://docker.m.daocloud.io
      https://docker.1ms.run
      https://docker.xuanyuan.me
      https://dockerproxy.net
    )
    for mirror in "${candidates[@]}"; do
      out="$(http_code "${mirror}/v2/")"
      if [[ "$out" == "200" || "$out" == "401" || "$out" == "302" ]]; then
        chosen+=("$mirror")
        info "镜像源可用：$mirror（HTTP $out）"
        if (( ${#chosen[@]} >= 2 )); then
          break
        fi
      fi
    done
    if [[ ${#chosen[@]} -eq 0 ]]; then
      warn "未找到可用的国内镜像源：镜像拉取可能失败，可用 --registry-mirror 手动指定"
      return 0
    fi
  fi

  # 已配置过则不动（避免每次重跑都重启 Docker、打断在跑的服务）
  if [[ -f "$DAEMON_JSON" ]]; then
    for m in "${chosen[@]}"; do
      if ! grep -q "$m" "$DAEMON_JSON" 2>/dev/null; then
        need=1
      fi
    done
  else
    need=1
  fi
  if [[ "$need" -eq 0 ]]; then
    info "镜像加速配置已存在，无需改动"
    return 0
  fi

  if [[ -f "$DAEMON_JSON" ]]; then
    backup="${DAEMON_JSON}.bak.$(date +%Y%m%d-%H%M%S)"
    if cp -a "$DAEMON_JSON" "$backup"; then
      info "已备份原配置：$backup"
    else
      warn "备份 daemon.json 失败，为避免损坏宿主机 Docker，跳过镜像加速"
      return 0
    fi
  fi

  if ! python3 - "$DAEMON_JSON" "${chosen[@]}" <<'PYEOF'
import json, os, sys
path, mirrors = sys.argv[1], sys.argv[2:]
data = {}
if os.path.exists(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f) or {}
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
current = data.get("registry-mirrors") or []
merged = []
for m in list(mirrors) + list(current):
    if isinstance(m, str) and m and m not in merged:
        merged.append(m)
data["registry-mirrors"] = merged
os.makedirs(os.path.dirname(path), exist_ok=True)
with open(path, "w", encoding="utf-8") as f:
    json.dump(data, f, indent=2, ensure_ascii=False)
    f.write("\n")
print("已写入 registry-mirrors: " + ", ".join(merged))
PYEOF
  then
    warn "写入 daemon.json 失败，跳过镜像加速"
    if [[ -n "$backup" ]]; then
      cp -a "$backup" "$DAEMON_JSON"
    fi
    return 0
  fi

  if restart_docker; then
    ok "镜像加速配置已生效"
    return 0
  fi

  warn "配置镜像加速后 Docker 未能启动，正在回滚 daemon.json"
  if [[ -n "$backup" ]]; then
    cp -a "$backup" "$DAEMON_JSON"
  else
    rm -f "$DAEMON_JSON"
  fi
  if restart_docker; then
    warn "已回滚到原配置，Docker 恢复正常；本次不启用镜像加速"
  else
    die "Docker 无法启动且回滚失败，请检查 $DAEMON_JSON 与 systemctl status docker"
  fi
}

# ---------------------------- .env 生成 -------------------------------------
prepare_env() {
  info "准备配置文件 .env ..."
  umask 077

  local cur
  cur="$(env_get MYSQL_ROOT_PASSWORD)"; [[ -n "$cur" && "$cur" != *CHANGE_ME* ]] || cur="$(gen_hex 24)"
  local mysql_root="$cur"

  cur="$(env_get MYSQL_PASSWORD)"; [[ -n "$cur" && "$cur" != *CHANGE_ME* ]] || cur="$(gen_hex 24)"
  local mysql_pass="$cur"

  cur="$(env_get MINIO_ROOT_PASSWORD)"; [[ -n "$cur" && "$cur" != *CHANGE_ME* ]] || cur="$(gen_hex 24)"
  local minio_pass="$cur"

  cur="$(env_get DOCSPACE_ADMIN_SECRET)"
  [[ -n "$cur" && "$cur" != *CHANGE_ME* && "$cur" != "docspace-dev-secret-change-me" ]] || cur="$(gen_hex 32)"
  local admin_secret="$cur"

  cur="$(env_get DOCSPACE_CREDENTIAL_ENCRYPTION_KEY)"
  [[ -n "$cur" ]] || cur="$(gen_fernet)"
  local fernet_key="$cur"

  local mysql_db mysql_user minio_user
  mysql_db="$(env_get MYSQL_DATABASE)"; mysql_db="${mysql_db:-docspace}"
  mysql_user="$(env_get MYSQL_USER)"; mysql_user="${mysql_user:-docspace}"
  minio_user="$(env_get MINIO_ROOT_USER)"; minio_user="${minio_user:-docspace}"

  # 端口：命令行 > 已有 .env > 默认（load_ports_from_env 通常已算好，这里兜底）
  if [[ -z "$MCP_PORT" ]]; then
    MCP_PORT="$(env_get DOCSPACE_PORT)"; MCP_PORT="${MCP_PORT:-54930}"
  fi
  if [[ -z "$ADMIN_PORT" ]]; then
    ADMIN_PORT="$(env_get DOCSPACE_ADMIN_PORT)"; ADMIN_PORT="${ADMIN_PORT##*:}"; ADMIN_PORT="${ADMIN_PORT:-54932}"
  fi
  if [[ -z "$ADMIN_HOST" ]]; then
    cur="$(env_get DOCSPACE_ADMIN_PORT)"
    if [[ -n "$cur" && "$cur" == *:* ]]; then ADMIN_HOST="${cur%%:*}"; fi
  fi
  ADMIN_HOST="${ADMIN_HOST:-127.0.0.1}"
  ADMIN_BIND="${ADMIN_HOST}:${ADMIN_PORT}"
  if [[ -z "$ACCOUNT_PORT" ]]; then
    ACCOUNT_PORT="$(env_get DOCSPACE_ACCOUNT_PORT)"; ACCOUNT_PORT="${ACCOUNT_PORT:-54933}"
  fi

  # 公网地址：命令行 > 已有 .env 推导 > 自动探测
  if [[ -z "$PUBLIC_HOST" ]]; then
    cur="$(env_get DOCSPACE_PUBLIC_BASE_URL)"
    if [[ -n "$cur" ]]; then
      PUBLIC_HOST="$(printf '%s' "$cur" | sed -E 's#^https?://##; s#[:/].*$##')"
    fi
  fi
  if [[ -z "$PUBLIC_HOST" || "$PUBLIC_HOST" == "127.0.0.1" || "$PUBLIC_HOST" == "localhost" ]]; then
    if PUBLIC_HOST="$(detect_public_ip)"; then
      ok "自动探测公网 IP：$PUBLIC_HOST（如有域名请用 --public-host 指定）"
    else
      PUBLIC_HOST="$(hostname -I 2>/dev/null | awk '{print $1}')"
      if [[ -z "$PUBLIC_HOST" ]]; then
        die "无法自动探测公网地址，请用 --public-host 指定服务器 IP 或域名"
      fi
      warn "未能探测公网 IP，暂用本机地址 $PUBLIC_HOST；如与实际访问地址不符请重跑 --public-host"
    fi
  fi

  # 初始账号
  if [[ -z "$ADMIN_USER" ]]; then
    ADMIN_USER="$(env_get DOCSPACE_SEED_ADMIN_USERNAME)"; ADMIN_USER="${ADMIN_USER:-ry19}"
  fi
  if [[ -z "$ADMIN_PASSWORD" ]]; then
    ADMIN_PASSWORD="$(env_get DOCSPACE_SEED_ADMIN_PASSWORD)"
  fi
  if [[ -z "$ADMIN_PASSWORD" ]]; then
    ADMIN_PASSWORD="$(gen_password)"
  fi
  validate_admin_password "$ADMIN_PASSWORD"

  if [[ -z "$TENANT_NAME" ]]; then
    TENANT_NAME="$(env_get DOCSPACE_BOOTSTRAP_TENANT_NAME)"; TENANT_NAME="${TENANT_NAME:-默认企业}"
  fi

  local vendor_user vendor_pass existing_tenant
  vendor_user="$(env_get DOCSPACE_SEED_VENDOR_USERNAME)"; vendor_user="${vendor_user:-tzdx}"
  vendor_pass="$(env_get DOCSPACE_SEED_VENDOR_PASSWORD)"
  [[ -n "$vendor_pass" ]] || vendor_pass="Vd$(openssl rand -hex 8)"
  existing_tenant="$(env_get DOCSPACE_ACCOUNT_TENANT_ID)"; existing_tenant="${existing_tenant:-0}"

  local public_base="http://${PUBLIC_HOST}:${MCP_PORT}"
  local account_base="http://${PUBLIC_HOST}:${ACCOUNT_PORT}"

  env_set DOCSPACE_ENV production
  env_set MYSQL_ROOT_PASSWORD "$mysql_root"
  env_set MYSQL_DATABASE "$mysql_db"
  env_set MYSQL_USER "$mysql_user"
  env_set MYSQL_PASSWORD "$mysql_pass"
  env_set MINIO_ROOT_USER "$minio_user"
  env_set MINIO_ROOT_PASSWORD "$minio_pass"
  # MinIO 官方镜像已停止维护、无法拉取，默认用兼容实现 pgsty/silo；需要时可在 .env 覆盖
  cur="$(env_get MINIO_IMAGE)"; cur="${cur:-pgsty/silo:RELEASE.2026-09-16T00-00-00Z}"
  env_set MINIO_IMAGE "$cur"
  env_set DOCSPACE_ADMIN_SECRET "$admin_secret"
  env_set DOCSPACE_CREDENTIAL_ENCRYPTION_KEY "$fernet_key"
  env_set DOCSPACE_SEED_ADMIN_USERNAME "$ADMIN_USER"
  env_set DOCSPACE_SEED_ADMIN_PASSWORD "$ADMIN_PASSWORD"
  env_set DOCSPACE_SEED_VENDOR_USERNAME "$vendor_user"
  env_set DOCSPACE_SEED_VENDOR_PASSWORD "$vendor_pass"
  env_set DOCSPACE_VENDOR_FULL_ACCESS "$(env_get DOCSPACE_VENDOR_FULL_ACCESS || true)"
  env_set DOCSPACE_PORT "$MCP_PORT"
  env_set DOCSPACE_ADMIN_PORT "$ADMIN_BIND"
  env_set DOCSPACE_ACCOUNT_PORT "$ACCOUNT_PORT"
  env_set DOCSPACE_ACCOUNT_REGISTRATION_ENABLED "$(env_get DOCSPACE_ACCOUNT_REGISTRATION_ENABLED || true)"
  env_set DOCSPACE_ACCOUNT_TENANT_ID "$existing_tenant"
  env_set DOCSPACE_ACCOUNT_PUBLIC_URL "$account_base"
  env_set DOCSPACE_MCP_PUBLIC_URL "${public_base}/mcp"
  env_set DOCSPACE_PUBLIC_BASE_URL "$public_base"
  env_set DOCSPACE_BOOTSTRAP_TENANT_NAME "$TENANT_NAME"
  env_set TZ Asia/Shanghai
  env_set DOCSPACE_MAX_UPLOAD_MB "$(env_get DOCSPACE_MAX_UPLOAD_MB || true)"
  env_set DOCSPACE_BACKGROUND_JOBS "$(env_get DOCSPACE_BACKGROUND_JOBS || true)"
  env_set DOCSPACE_VISION_BASE_URL "$(env_get DOCSPACE_VISION_BASE_URL || true)"
  env_set DOCSPACE_VISION_API_KEY "$(env_get DOCSPACE_VISION_API_KEY || true)"
  env_set DOCSPACE_VISION_MODEL "$(env_get DOCSPACE_VISION_MODEL || true)"

  # 空值补默认（env_set 上面的空值会写成 "KEY="，这里统一修正）
  [[ -n "$(env_get DOCSPACE_VENDOR_FULL_ACCESS)" ]] || env_set DOCSPACE_VENDOR_FULL_ACCESS false
  [[ -n "$(env_get DOCSPACE_ACCOUNT_REGISTRATION_ENABLED)" ]] || env_set DOCSPACE_ACCOUNT_REGISTRATION_ENABLED false
  [[ -n "$(env_get DOCSPACE_MAX_UPLOAD_MB)" ]] || env_set DOCSPACE_MAX_UPLOAD_MB 50
  [[ -n "$(env_get DOCSPACE_BACKGROUND_JOBS)" ]] || env_set DOCSPACE_BACKGROUND_JOBS true
  [[ -n "$(env_get DOCSPACE_VISION_MODEL)" ]] || env_set DOCSPACE_VISION_MODEL qwen-vl-max

  # --enable-registration 优先于 .env 中的既有取值（只升不降，关闭请手改 .env）
  if [[ "$ENABLE_REGISTRATION" -eq 1 ]]; then
    env_set DOCSPACE_ACCOUNT_REGISTRATION_ENABLED true
  fi

  chmod 600 "$ENV_FILE"
  ok ".env 已就绪（600）：MCP $MCP_PORT / 后台 $ADMIN_BIND / 用户站点 $ACCOUNT_PORT"
  if [[ "$(env_get DOCSPACE_ACCOUNT_REGISTRATION_ENABLED)" == "true" ]]; then
    ok "自助注册已开启：http://${PUBLIC_HOST}:${ACCOUNT_PORT}/register（仍需后台审核）"
  fi

  if [[ "$ADMIN_PASSWORD" == "Tzdx*%!2023" ]]; then
    warn "初始超管密码是仓库公开默认值，强烈建议改用 --admin-password 指定强密码"
  fi
}

# ---------------------------- 部署流程 --------------------------------------
build_image() {
  if [[ "$SKIP_BUILD" -eq 1 ]]; then
    warn "已跳过镜像构建（--skip-build）"
    return
  fi
  info "构建镜像（首次约 5-15 分钟，取决于网络与机器性能）..."
  (cd "$DEPLOY_DIR" && docker compose build docspace) \
    || die "镜像构建失败。可重试：cd $DEPLOY_DIR && docker compose build docspace"
  ok "镜像构建完成"
}

show_infra_logs() {
  (cd "$DEPLOY_DIR" && docker compose ps) || true
  (cd "$DEPLOY_DIR" && docker compose logs --tail=60 mysql minio) || true
}

# 直连拉不到的镜像，按加速源逐个尝试，成功后打回原名，供 compose 直接复用
pull_with_mirrors() {
  local img="$1" ref m first
  [[ -n "$img" ]] || return 1
  docker image inspect "$img" >/dev/null 2>&1 && return 0

  # 镜像名首段若已带仓库域名/端口（如 harbor.example.com:5000/xxx），不再拼接加速源
  first="${img%%/*}"
  if [[ "$img" == *"/"* && ( "$first" == *"."* || "$first" == *":"* ) ]]; then
    docker pull "$img" >/dev/null 2>&1 && return 0
    return 1
  fi

  for m in "${REGISTRY_MIRRORS[@]+"${REGISTRY_MIRRORS[@]}"}" \
           docker.m.daocloud.io docker.1ms.run docker.xuanyuan.me; do
    ref="${m%/}/${img}"
    info "尝试从镜像源拉取：$ref"
    if docker pull "$ref" >/dev/null 2>&1; then
      docker tag "$ref" "$img"
      ok "已拉取并标记为：$img"
      return 0
    fi
  done
  return 1
}

start_infra() {
  info "启动 MySQL 与对象存储（对象存储为 MinIO 兼容实现）..."
  local out rc storage_image
  storage_image="$(env_get MINIO_IMAGE)"; storage_image="${storage_image:-pgsty/silo:RELEASE.2026-09-16T00-00-00Z}"

  out="$(cd "$DEPLOY_DIR" && docker compose up -d mysql minio 2>&1)"; rc=$?
  printf '%s\n' "$out"
  if [[ $rc -ne 0 ]]; then
    warn "直接启动失败，尝试通过镜像源补齐对象存储镜像（$storage_image）..."
    if pull_with_mirrors "$storage_image"; then
      (cd "$DEPLOY_DIR" && docker compose up -d mysql minio) || {
        show_infra_logs
        die "MySQL/对象存储启动失败（已补齐镜像仍失败，见上方日志）"
      }
    else
      show_infra_logs
      die "MySQL/对象存储启动失败：对象存储镜像 $storage_image 拉取不到。MinIO 官方镜像已停止维护、无法拉取，可改用 .env 里 MINIO_IMAGE=pgsty/silo:RELEASE.2026-09-16T00-00-00Z，或 --registry-mirror 指定可用加速源"
    fi
  fi

  if ! wait_health mysql minio; then
    show_infra_logs
    die "MySQL/对象存储未在 180 秒内就绪，查看日志：cd $DEPLOY_DIR && docker compose logs --tail=100 mysql minio"
  fi
  ok "MySQL 与对象存储已就绪"
}

run_migrations() {
  info "幂等建表/升级 schema ..."
  (cd "$DEPLOY_DIR" && docker compose run --rm --no-deps --entrypoint python docspace -m scripts.upgrade) \
    || die "数据库升级失败（scripts.upgrade）"
  ok "数据库 schema 已就绪"
}

run_bootstrap() {
  if [[ "$SKIP_INIT" -eq 1 ]]; then
    warn "已跳过初始化（--skip-init）：未创建租户/超管"
    TENANT_ID="$(env_get DOCSPACE_ACCOUNT_TENANT_ID)"
    # 首次部署时该键是占位 0，不能当成真实租户 id 写进凭据文件
    if [[ "$TENANT_ID" == "0" ]]; then TENANT_ID=""; fi
    MCP_KEY=""
    ADMIN_USER="$(env_get DOCSPACE_SEED_ADMIN_USERNAME)"
    return
  fi

  info "创建必要基线数据（租户 / 超管 / 共享区 / 资质库，不建演示数据）..."
  local out
  local -a boot_args=(--tenant-name "$TENANT_NAME" --admin-username "$ADMIN_USER")
  # 升级场景优先按已有租户 id 复用：租户名可能被改过或从容器恢复不到，
  # 只按名称匹配会报「库中已有租户但名称不一致」而中断整个部署。
  local tid_env
  tid_env="$(env_get DOCSPACE_ACCOUNT_TENANT_ID)"
  if [[ -z "$TENANT_ID_ARG" && "$tid_env" =~ ^[1-9][0-9]*$ ]]; then
    TENANT_ID_ARG="$tid_env"
    info "复用已有租户 id=$TENANT_ID_ARG（来自 .env 的 DOCSPACE_ACCOUNT_TENANT_ID）"
  fi
  [[ -n "$TENANT_ID_ARG" ]] && boot_args+=(--tenant-id "$TENANT_ID_ARG")
  [[ "$RESET_ADMIN_PASSWORD" -eq 1 ]] && boot_args+=(--reset-password)
  [[ "$WITH_VENDOR" -eq 1 ]] && boot_args+=(--with-vendor)
  out="$(cd "$DEPLOY_DIR" && docker compose run --rm --no-deps --entrypoint python docspace -m scripts.bootstrap "${boot_args[@]}" 2>&1)" || {
    printf '%s\n' "$out" >&2
    die "初始化失败（scripts.bootstrap）"
  }
  printf '%s\n' "$out"

  TENANT_ID="$(printf '%s\n' "$out" | sed -n 's/.*"tenant_id": *\([0-9][0-9]*\).*/\1/p' | tail -n1)"
  ADMIN_USER="$(printf '%s\n' "$out" | sed -n 's/.*"admin_username": *"\([^"]*\)".*/\1/p' | tail -n1)"
  MCP_KEY="$(printf '%s\n' "$out" | sed -n 's/.*"mcp_key": *"\([^"]*\)".*/\1/p' | tail -n1)"
  ADMIN_CREATED="$(printf '%s\n' "$out" | sed -n 's/.*"admin_created": *\(true\|false\).*/\1/p' | tail -n1)"
  PASSWORD_RESET="$(printf '%s\n' "$out" | sed -n 's/.*"password_reset": *\(true\|false\).*/\1/p' | tail -n1)"

  if [[ "$ADMIN_CREATED" == "true" || "$PASSWORD_RESET" == "true" ]]; then
    PASSWORD_SYNCED=true
  else
    PASSWORD_SYNCED=false
  fi

  [[ -n "$TENANT_ID" ]] || die "未能从初始化输出中解析 tenant_id"
  [[ -n "$ADMIN_USER" ]] || die "未能从初始化输出中解析 admin_username"

  env_set DOCSPACE_ACCOUNT_TENANT_ID "$TENANT_ID"
  ok "基线数据就绪：租户 id=$TENANT_ID，超管=$ADMIN_USER"
}

# 读取超管同步密钥并写进 .env：给 scripts/sync_folder.py 这类脚本用，
# 与登录密码无关（改密码不会变），也可在后台「同步密钥」里查看。
fetch_sync_key() {
  if [[ "$SKIP_INIT" -eq 1 ]]; then
    SYNC_KEY=""
    warn "已跳过初始化（--skip-init）：未读取同步密钥"
    return 0
  fi
  info "读取超管同步密钥（脚本同步用）..."
  local out key
  out="$(cd "$DEPLOY_DIR" && docker compose run --rm --no-deps --entrypoint python docspace \
        -m scripts.sync_key --username "$ADMIN_USER" --json 2>&1)" || {
    printf '%s\n' "$out" >&2
    warn "读取同步密钥失败（不影响部署）；可在后台「同步密钥」查看"
    SYNC_KEY=""
    return 0
  }
  key="$(printf '%s\n' "$out" | sed -n 's/.*"sync_key": *"\([^"]*\)".*/\1/p' | tail -n1)"
  if [[ -z "$key" ]]; then
    warn "未能解析同步密钥；可在后台「同步密钥」查看"
    SYNC_KEY=""
    return 0
  fi
  SYNC_KEY="$key"
  env_set DOCSPACE_SYNC_KEY "$SYNC_KEY"
  ok "同步密钥已写入 $ENV_FILE（DOCSPACE_SYNC_KEY，600）"
}

start_app() {
  info "启动应用（后端 + 管理后台 + 用户站点）..."
  (cd "$DEPLOY_DIR" && docker compose up -d docspace) || die "应用容器启动失败"

  if ! wait_http "http://127.0.0.1:${ADMIN_PORT}/" 200 150; then
    (cd "$DEPLOY_DIR" && docker compose logs --tail=120 docspace) || true
    die "管理后台未就绪，已输出最近日志（见上）"
  fi

  # nginx 先起来就会返回静态页 200，此时 uvicorn 可能仍在 startup，接口是 502。
  # 以 MCP 端点返回 401/400（说明后端已接管请求）作为「真正就绪」的判据。
  local i code
  code=""
  for i in $(seq 1 60); do
    code="$(http_code_post "http://127.0.0.1:${MCP_PORT}/mcp" 5 \
      -H 'Content-Type: application/json' -d '{}')"
    if [[ "$code" == "401" || "$code" == "400" ]]; then
      ok "应用已启动"
      return 0
    fi
    sleep 2
  done
  (cd "$DEPLOY_DIR" && docker compose logs --tail=120 docspace) || true
  die "后端 API 未在 120 秒内就绪（最后一次 HTTP ${code:-000}），已输出最近日志（见上）"
}

verify_deployment() {
  info "执行健康检查 ..."
  local code resp

  code="$(http_code "http://127.0.0.1:${ADMIN_PORT}/")"
  [[ "$code" == "200" ]] && ok "管理后台页面：HTTP 200" || fail "管理后台页面异常：HTTP $code"

  local login_body
  login_body="$(printf '{"username":"%s","password":"%s"}' "$ADMIN_USER" "$ADMIN_PASSWORD")"
  resp="$(printf '%s' "$login_body" | curl -sS -m 10 -X POST \
    -H 'Content-Type: application/json' --data-binary @- \
    "http://127.0.0.1:${ADMIN_PORT}/api/admin/login" 2>/dev/null || true)"
  if [[ "$resp" == *'"token"'* ]]; then
    ok "管理后台登录：通过（$ADMIN_USER）"
  elif [[ "${PASSWORD_SYNCED:-}" == "true" ]]; then
    fail "管理后台登录失败：$resp"
  else
    warn "管理后台登录未通过（超管已存在，可能已在后台改过密码）；如需同步密码请加 --reset-admin-password"
  fi

  code="$(http_code "http://127.0.0.1:${ACCOUNT_PORT}/")"
  [[ "$code" == "200" ]] && ok "用户站点：HTTP 200" || fail "用户站点异常：HTTP $code"

  code="$(http_code_post "http://127.0.0.1:${MCP_PORT}/mcp" 10 \
    -H 'Content-Type: application/json' -d '{}')"
  [[ "$code" == "401" || "$code" == "400" ]] && ok "MCP 未授权访问：已拦截（HTTP $code）" \
    || fail "MCP 鉴权异常：期望 401/400，实际 $code"

  if [[ -n "${MCP_KEY:-}" ]]; then
    code="$(http_code_post "http://127.0.0.1:${MCP_PORT}/mcp" 15 \
      -H 'Content-Type: application/json' \
      -H 'Accept: application/json, text/event-stream' \
      -H "Authorization: Bearer ${MCP_KEY}" \
      -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"oneclick","version":"1"}}}')"
    [[ "$code" == "200" ]] && ok "MCP 鉴权调用：通过" || fail "MCP 鉴权调用失败：HTTP $code"
  else
    warn "未取得 MCP 密钥，跳过 MCP 鉴权调用检查"
  fi

  if [[ "$FAIL_COUNT" -gt 0 ]]; then
    (cd "$DEPLOY_DIR" && docker compose ps) || true
    die "健康检查存在 $FAIL_COUNT 项失败，请查看日志：cd $DEPLOY_DIR && docker compose logs --tail=200 docspace"
  fi
}

write_credentials() {
  local backup_note="" pw_note=""
  if [[ "${PASSWORD_SYNCED:-}" != "true" ]]; then
    pw_note="（超管已存在；若已在后台改过密码，以实际为准）"
  fi
  if [[ "$WITH_BACKUP_CRON" -eq 1 ]]; then
    backup_note="

备份：
  已安装每日 03:00 定时备份（宿主机 $DEPLOY_DIR/backups）
  手动备份：cd $DEPLOY_DIR && docker compose exec -T docspace python -m scripts.backup --outdir /data/backups"
  fi

  local admin_block
  if [[ "$ADMIN_HOST" == "0.0.0.0" ]]; then
    admin_block="管理后台（公网开放）：
  URL: http://${PUBLIC_HOST}:${ADMIN_PORT}
  用户名: ${ADMIN_USER}
  密码: ${ADMIN_PASSWORD}${pw_note}"
  else
    admin_block="管理后台（仅本机回环，不对外暴露）：
  URL: http://127.0.0.1:${ADMIN_PORT}
  SSH 隧道: ssh -L ${ADMIN_PORT}:127.0.0.1:${ADMIN_PORT} <用户>@${PUBLIC_HOST}
  本机访问: http://localhost:${ADMIN_PORT}
  用户名: ${ADMIN_USER}
  密码: ${ADMIN_PASSWORD}${pw_note}"
  fi

  local mcp_key_disp="${MCP_KEY:-(未取得；可在管理后台查看/重置)}"
  local sync_key_disp="${SYNC_KEY:-（未读取；可在后台「同步密钥」查看）}"
  local mcp_key_json="${MCP_KEY:-<未取得，请在管理后台生成后替换>}"
  local mcp_json
  mcp_json=$(cat <<JSON
{
  "mcpServers": {
    "docspace": {
      "url": "http://${PUBLIC_HOST}:${MCP_PORT}/mcp",
      "headers": {"Authorization": "Bearer ${mcp_key_json}"}
    }
  }
}
JSON
)

  umask 077
  cat >"$CRED_FILE" <<EOF
# AgentDocSpace 初始凭据（$(date '+%F %T') 生成，权限 600）
# 请转存到密码管理器后删除本文件；不要提交到 git。

租户：
  id: ${TENANT_ID:-(未初始化)}
  名称: ${TENANT_NAME}

${admin_block}

MCP（agent 接入）：
  URL: http://${PUBLIC_HOST}:${MCP_PORT}/mcp
  API Key: ${mcp_key_disp}
  客户端配置（粘贴到 Claude Desktop / Cursor / 其他 MCP 客户端的 mcpServers）：
${mcp_json}

脚本同步密钥（scripts/sync_folder.py 专用；与登录密码无关，改密码不变）：
  密钥: ${sync_key_disp}
  存放: ${ENV_FILE} 的 DOCSPACE_SYNC_KEY（600）
  重新获取: 后台「同步密钥」，或执行
            cd ${DEPLOY_DIR} && docker compose run --rm --no-deps --entrypoint python docspace -m scripts.sync_key --username ${ADMIN_USER}
  同步用法: python3 scripts/sync_folder.py --server http://${PUBLIC_HOST}:${ADMIN_PORT} --sync-key "\$DOCSPACE_SYNC_KEY" --dept <部门名> --src <本地目录>
            （密钥模式是「整库清空后全量重传」，先加 --dry-run 看清单）

用户站点（普通用户，独立于管理后台）：
  注册: http://${PUBLIC_HOST}:${ACCOUNT_PORT}/register   （提交后需后台「用户管理 → 注册审核」批准）
  登录: http://${PUBLIC_HOST}:${ACCOUNT_PORT}/login
  我的 MCP 配置: http://${PUBLIC_HOST}:${ACCOUNT_PORT}/mcp-config（登录后自动带本人密钥）

关键文件（密钥存放位置）：
  初始凭据: ${CRED_FILE}（600，含超管密码与 MCP Key）
  环境配置: ${ENV_FILE}（600，含主密钥 DOCSPACE_CREDENTIAL_ENCRYPTION_KEY）
  密钥主密钥: DOCSPACE_CREDENTIAL_ENCRYPTION_KEY（丢失将无法解密已保存的 MCP 密钥）
  日志: ${LOG_FILE}

运维：
  状态: cd ${DEPLOY_DIR} && docker compose ps
  日志: cd ${DEPLOY_DIR} && docker compose logs -f docspace
  升级: cd ${DEPLOY_DIR} && docker compose run --rm --no-deps --entrypoint python docspace -m scripts.upgrade
  重启: cd ${DEPLOY_DIR} && docker compose up -d
  备份: cd ${DEPLOY_DIR} && docker compose exec -T docspace python -m scripts.backup --outdir /data/backups
${backup_note}

回滚（代码）：
  cd ${APP_DIR} && git reset --hard <上一个稳定 tag>
  # 注意：升级只前进不回退，库要回滚只能用备份恢复。
EOF
  chmod 600 "$CRED_FILE"
  ok "初始凭据已写入：$CRED_FILE（600）"
}

setup_backup_cron() {
  [[ "$WITH_BACKUP_CRON" -eq 1 ]] || return 0
  info "安装每日备份定时任务 ..."
  cat >/etc/cron.d/docspace-backup <<EOF
# AgentDocSpace 每日 03:00 备份（跟随容器；保留策略由 scripts.backup 管理）
0 3 * * * root cd ${DEPLOY_DIR} && docker compose exec -T docspace python -m scripts.backup --outdir /data/backups >> /var/log/docspace-backup.log 2>&1
EOF
  chmod 644 /etc/cron.d/docspace-backup
  mkdir -p "$DEPLOY_DIR/backups"
  ok "备份任务已安装（/etc/cron.d/docspace-backup），输出 $DEPLOY_DIR/backups"
}

# 按实际启用的防火墙给出放行命令：Debian 系多为 ufw，CentOS/RHEL 系多为 firewalld
print_firewall_hint() {
  local -a ports=("$MCP_PORT" "$ACCOUNT_PORT")
  if [[ "$ADMIN_HOST" == "0.0.0.0" ]]; then
    ports+=("$ADMIN_PORT")
  fi

  local cmd="" p
  if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
    for p in "${ports[@]}"; do cmd+="ufw allow ${p}/tcp; "; done
    warn "检测到 ufw 已启用：请手动执行 ${cmd%; }"
    return 0
  fi

  if command -v firewall-cmd >/dev/null 2>&1 && firewall-cmd --state 2>/dev/null | grep -qx "running"; then
    for p in "${ports[@]}"; do cmd+="firewall-cmd --permanent --add-port=${p}/tcp; "; done
    warn "检测到 firewalld 已启用：请手动执行 ${cmd%; }；然后执行 firewall-cmd --reload"
    return 0
  fi
}

print_summary() {
  local plan="首次部署"
  local admin_lines ports_line admin_tip
  if [[ "${INITIAL_ENV_EXISTED:-0}" -eq 1 ]]; then
    plan="升级/重启"
  fi

  if [[ "$ADMIN_HOST" == "0.0.0.0" ]]; then
    admin_lines="  管理后台      http://${PUBLIC_HOST}:${ADMIN_PORT}   （已对公网开放）"
    ports_line="  1. 云安全组/防火墙放行 TCP ${MCP_PORT}、${ACCOUNT_PORT} 与 ${ADMIN_PORT}"
    admin_tip="  2. 管理后台已开放公网（${ADMIN_PORT}），建议在安全组限定来源 IP"
  else
    admin_lines="  管理后台      http://127.0.0.1:${ADMIN_PORT}   （仅本机；远程用 SSH 隧道）
                ssh -L ${ADMIN_PORT}:127.0.0.1:${ADMIN_PORT} <用户>@${PUBLIC_HOST}"
    ports_line="  1. 云安全组/防火墙放行 TCP ${MCP_PORT} 与 ${ACCOUNT_PORT}"
    admin_tip="  2. 管理后台端口 ${ADMIN_PORT} 不要对公网放行（当前只绑 127.0.0.1）"
  fi

  local mcp_key_disp="${MCP_KEY:-(未取得；可在管理后台查看/重置)}"
  local sync_key_disp="${SYNC_KEY:-（未读取；可在后台「同步密钥」查看）}"
  local mcp_key_json="${MCP_KEY:-<未取得，请在管理后台生成后替换>}"
  local mcp_json
  mcp_json=$(cat <<JSON
{
  "mcpServers": {
    "docspace": {
      "url": "http://${PUBLIC_HOST}:${MCP_PORT}/mcp",
      "headers": {"Authorization": "Bearer ${mcp_key_json}"}
    }
  }
}
JSON
)

  cat <<EOF

$(printf '%s' "$C_GRN")================ 部署完成（${plan}） ================$(printf '%s' "$C_RST")

${admin_lines}
  MCP 端点      http://${PUBLIC_HOST}:${MCP_PORT}/mcp
  MCP Key       ${mcp_key_disp}
  用户登录      http://${PUBLIC_HOST}:${ACCOUNT_PORT}/login
  用户注册      http://${PUBLIC_HOST}:${ACCOUNT_PORT}/register   （提交后需后台审核）
  初始凭据      ${CRED_FILE}（600，含超管密码与 MCP Key）
  同步密钥      ${sync_key_disp}
  存放位置      ${ENV_FILE} 的 DOCSPACE_SYNC_KEY（600，脚本同步用；改密码不变）
                另存一份在 ${CRED_FILE} 的「脚本同步密钥」段落

$(printf '%s' "$C_YEL")MCP 客户端配置（整段复制到 Claude Desktop / Cursor 等客户端的 mcpServers）$(printf '%s' "$C_RST")

${mcp_json}

  体检结果      警告 ${WARN_COUNT} 项，失败 ${FAIL_COUNT} 项
  部署日志      ${LOG_FILE}
  主密钥        ${ENV_FILE} 里的 DOCSPACE_CREDENTIAL_ENCRYPTION_KEY（丢失则无法解密已存密钥）

$(printf '%s' "$C_YEL")上线前请确认：$(printf '%s' "$C_RST")
${ports_line}
${admin_tip}
  3. 备份 .env（尤其 DOCSPACE_CREDENTIAL_ENCRYPTION_KEY），丢失无法恢复 MCP 密钥
  4. 首次登录后尽快改掉初始超管密码，并在后台核对用户与部门
EOF

  print_firewall_hint
}

# 解析 compose 项目名（容器/卷/网络前缀）。docker-compose.yml 已写死
# name: ${COMPOSE_PROJECT_NAME:-agentdocspace-deploy}；老部署此前项目名取目录名（deploy），
# 直接切到新名字会新建一套空卷、旧数据像「消失」了，所以检测到旧卷就沿用 deploy。
# 结果写回 .env，这样摘要里打印的 `docker compose ...` 手工命令也落在同一个项目上。
resolve_compose_project() {
  local cur="${COMPOSE_PROJECT_NAME:-}"
  if [[ -z "$cur" ]]; then
    cur="$(env_get COMPOSE_PROJECT_NAME)"
  fi
  if [[ -z "$cur" ]]; then
    if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1 \
       && docker volume ls -q 2>/dev/null | grep -qx 'deploy_mysql_data'; then
      cur=deploy
      info "检测到旧版数据卷 deploy_mysql_data，compose 项目名沿用 deploy（数据不动）"
    else
      cur=agentdocspace-deploy
    fi
  fi
  COMPOSE_PROJECT_NAME="$cur"
  export COMPOSE_PROJECT_NAME
  if [[ "$CHECK_ONLY" -ne 1 ]]; then
    env_set COMPOSE_PROJECT_NAME "$cur"
  fi
  ok "compose 项目名：${cur}"
}

# ---------------------------- 主流程 ----------------------------------------
info "AgentDocSpace 一键部署 $(date '+%F %T')"
info "项目目录：$APP_DIR"
if [[ "$CHECK_ONLY" -eq 1 ]]; then
  info "只体检模式：不安装、不启动、不写日志文件"
else
  info "日志文件：$LOG_FILE"
fi

# .env 丢失但容器还在时，先按容器现状恢复，避免被当成首次部署重新生成密钥
recover_env_from_containers

load_ports_from_env
resolve_compose_project
INITIAL_ENV_EXISTED=0
if [[ -f "$ENV_FILE" ]]; then
  INITIAL_ENV_EXISTED=1
fi

run_checks

if [[ "$CHECK_ONLY" -eq 1 ]]; then
  printf '\n===== 体检结果：失败 %s 项，警告 %s 项 =====\n' "$FAIL_COUNT" "$WARN_COUNT"
  if [[ "$FAIL_COUNT" -gt 0 ]]; then
    echo "存在阻断项。修复后重跑：sudo bash $SELF"
    echo "（未安装的依赖可直接执行 sudo bash $SELF 自动安装）"
    exit 1
  fi
  echo "体检通过，可以执行：sudo bash $SELF --public-host <IP或域名>"
  exit 0
fi

if [[ "$FAIL_COUNT" -gt 0 ]]; then
  warn "体检存在 $FAIL_COUNT 项阻断问题，将尝试自动修复可修复项（Docker/基础命令）"
fi

install_base_packages
install_docker
configure_registry_mirror

# 安装完成后重新体检一次：避免把「安装前缺 Docker」的失败带进后续判断
FAIL_COUNT=0
WARN_COUNT=0
check_repo_files
check_commands
check_docker

prepare_env
check_ports
if [[ "$FAIL_COUNT" -gt 0 ]]; then
  die "端口/环境仍有 $FAIL_COUNT 项阻断问题，请按上方提示处理后重跑"
fi

build_image
start_infra
run_migrations
run_bootstrap
start_app
verify_deployment
fetch_sync_key
write_credentials
setup_backup_cron

print_summary
