"""muse2api 配置。"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field

_DEFAULT_BASE_DIR = os.path.dirname(os.path.abspath(__file__))


# An explicit deployment key wins; Compose also passes an empty value by default.
API_KEY_FROM_ENV = bool(os.environ.get("MUSE2API_KEY", "").strip())


def _load_dotenv():
    """自动加载项目根目录下的 .env 文件（不覆盖已存在的系统环境变量）。"""
    base = os.environ.get("MUSE2API_HOME", "").strip() or _DEFAULT_BASE_DIR
    env_path = os.path.join(base, ".env")
    if not os.path.isfile(env_path):
        return
    text = None
    for enc in ("utf-8-sig", "gb18030"):
        try:
            with open(env_path, encoding=enc) as f:
                text = f.read()
            break
        except UnicodeDecodeError:
            continue
        except OSError:
            return
    if text is None:
        return
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("export ") and len(s) > 7:
            s = s[7:].lstrip()
        if "=" not in s:
            continue
        k, v = s.split("=", 1)
        k = k.strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        if k and (k not in os.environ or (k == "MUSE2API_KEY" and not API_KEY_FROM_ENV)):
            os.environ[k] = v


_load_dotenv()


def _env(key: str, default: str) -> str:
    return os.environ.get(key, default)


def _env_nonempty(key: str, default: str) -> str:
    return os.environ.get(key, "").strip() or default


def _env_int(key: str, default: int, *, min_val: int | None = None,
             max_val: int | None = None, fallback_on_max: bool = False) -> int:
    raw = os.environ.get(key, "").strip()
    if not raw:
        val = default
    else:
        try:
            val = int(raw)
        except ValueError:
            val = default
    if fallback_on_max and ((min_val is not None and val < min_val) or (max_val is not None and val > max_val)):
        return default
    if min_val is not None:
        val = max(min_val, val)
    if max_val is not None:
        val = min(max_val, val)
    return val


def _detect_chromium() -> str:
    """优先使用 MUSE2API_CHROMIUM；若未设置或路径不存在，则自动探测系统已安装的 Chromium/Chrome。"""
    configured = os.environ.get("MUSE2API_CHROMIUM", "").strip()
    if configured and (os.path.isfile(configured) or shutil.which(configured)):
        return configured
    local_appdata = os.environ.get("LOCALAPPDATA", "").strip()
    candidates = [
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/snap/bin/chromium",
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
        "chromium",
        "chromium-browser",
        "google-chrome",
        "chrome",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    ]
    if local_appdata:
        candidates.insert(
            candidates.index(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
            os.path.join(local_appdata, "Google", "Chrome", "Application", "chrome.exe"),
        )
    for c in candidates:
        if os.path.isfile(c) or shutil.which(c):
            return c
    return configured or "chromium"


def _detect_canvas_dir(base_dir: str) -> str:
    """自动定位内置无限画布静态构建目录（canvas/ 或相邻 infinite-canvas/apps/web/dist）。"""
    configured = os.environ.get("MUSE2API_CANVAS_DIR", "").strip()
    if configured:
        return configured
    local_dir = os.path.join(base_dir, "canvas")
    if os.path.isfile(os.path.join(local_dir, "index.html")):
        return local_dir
    sibling_dir = os.path.normpath(os.path.join(base_dir, "..", "infinite-canvas", "apps", "web", "dist"))
    if os.path.isfile(os.path.join(sibling_dir, "index.html")):
        return sibling_dir
    return local_dir


@dataclass
class Config:
    base_dir: str = field(default_factory=lambda: _env_nonempty("MUSE2API_HOME", _DEFAULT_BASE_DIR))
    host: str = field(default_factory=lambda: _env_nonempty("MUSE2API_HOST", "0.0.0.0"))
    port: int = field(default_factory=lambda: _env_int("MUSE2API_PORT", 18610, min_val=1, max_val=65535, fallback_on_max=True))

    # 浏览器
    chromium: str = field(default_factory=_detect_chromium)
    cdp_port: int = field(default_factory=lambda: _env_int("MUSE2API_CDP_PORT", 19210, min_val=1, max_val=65535, fallback_on_max=True))
    home_dir: str = field(default_factory=lambda: _env_nonempty("MUSE2API_HOME_DIR", os.path.expanduser("~")))
    extra_path: str = field(default_factory=lambda: _env("MUSE2API_EXTRA_PATH", "/snap/bin"))
    site_url: str = field(default_factory=lambda: _env_nonempty("MUSE2API_SITE", "https://muse.ai/"))
    login_wait: int = field(default_factory=lambda: _env_int("MUSE2API_LOGIN_WAIT", 60, min_val=1))

    # 浏览器 profile 根目录。
    # 踩过的坑：snap 版 chromium 受 AppArmor 约束，只能读写 $HOME 下的路径。
    # 传 --user-data-dir=/opt/... 或 /tmp/... 不会报错，但会被静默忽略，
    # 浏览器回落到 ~/snap/chromium/common/chromium。
    # 所以必须落在 $HOME 下（不要用点开头的隐藏目录，snap 的 home 接口排除隐藏文件）。
    profile_root: str = field(
        default_factory=lambda: _env_nonempty("MUSE2API_PROFILE_ROOT",
                                              os.path.join(os.path.expanduser("~"),
                                                           "muse2api-profiles")))

    # 鉴权
    api_key: str = field(default_factory=lambda: _env("MUSE2API_KEY", "").strip())

    # 对外地址（管理页面显示「接入地址」用；留空则页面用当前域名兜底）
    public_base: str = field(
        default_factory=lambda: _env("MUSE2API_PUBLIC_BASE", ""))

    # 允许跨域调用导入接口的来源（Cookie 助手脚本从 muse.ai 页面提交时用）
    cors_origins: str = field(
        default_factory=lambda: _env("MUSE2API_CORS_ORIGINS",
                                     "https://muse.ai,https://www.muse.ai"))

    # 生成
    image_timeout: int = field(default_factory=lambda: _env_int("MUSE2API_IMAGE_TIMEOUT", 240, min_val=1))
    video_timeout: int = field(default_factory=lambda: _env_int("MUSE2API_VIDEO_TIMEOUT", 600, min_val=1))
    chat_timeout: int = field(default_factory=lambda: _env_int("MUSE2API_CHAT_TIMEOUT", 300, min_val=1))
    max_concurrency: int = field(default_factory=lambda: _env_int("MUSE2API_CONCURRENCY", 2, min_val=1, max_val=32))

    # 参考图输入默认只允许调用方直接提供数据和公网 URL。
    # 仅可信单用户部署可显式设为 1 恢复服务器本地文件或私网抓取。
    ref_image_local_files: bool = field(
        default_factory=lambda: _env("MUSE2API_REF_IMAGE_LOCAL_FILES", "0").strip() == "1")
    ref_image_private_fetch: bool = field(
        default_factory=lambda: _env("MUSE2API_REF_IMAGE_PRIVATE_FETCH", "0").strip() == "1")

    # 工具调用（function calling）协议适配开关，**默认关闭**。
    # 实测 muse.ai 的助手会明确拒绝输出"伪工具调用"（原话：「我不会按这种 JSON
    # 格式输出'伪工具调用'」），强行注入协议反而会污染正常回答。
    # 所以默认只做「参数兼容」（客户端传 tools 不会 422），不注入、不解析。
    # 若目标模型行为有变，可设 MUSE2API_TOOL_PROTOCOL=1 打开这层适配再试。
    tool_protocol: bool = field(
        default_factory=lambda: _env("MUSE2API_TOOL_PROTOCOL", "0").strip() == "1")

    # 用量估算（默认关闭）。muse.ai 网页不返回 token 数，所以 usage 默认全是 0。
    # 设 MUSE2API_ESTIMATE_USAGE=1 后，对话类接口（/v1/chat/completions、/v1/responses、/v1/messages）
    # 按字符粗估 token：CJK 字符每字算 1，其余每 4 个字符算 1；响应头带
    # X-Muse2api-Usage: estimated，提醒下游这是估算值，不是上游计量。
    estimate_usage: bool = field(
        default_factory=lambda: _env("MUSE2API_ESTIMATE_USAGE", "0").strip() == "1")

    # 保活设置：是否对已禁用的账号执行自动保活，**默认关闭**。
    # 开启后，被管理员在后台手动禁用的账号仍会由后台守护进程执行自动保活与 VM 唤醒，
    # 保持会话活性不失效，但依然不会参与正常业务生图、生视频与对话轮转调度。
    keepalive_disabled_accounts: bool = field(
        default_factory=lambda: _env("MUSE2API_KEEPALIVE_DISABLED_ACCOUNTS", "0").strip() == "1")

    # 存储清理：临时下载目录默认保留 2 小时；历史媒体默认 0（永久保留，可按天数开启自动清理）
    download_temp_ttl: int = field(
        default_factory=lambda: _env_int("MUSE2API_DOWNLOAD_TEMP_TTL", 7200, min_val=600))
    media_retention_days: int = field(
        default_factory=lambda: _env_int("MUSE2API_MEDIA_RETENTION_DAYS", 0, min_val=0))
    max_tasks: int = field(
        default_factory=lambda: _env_int("MUSE2API_MAX_TASKS", 2000, min_val=0))
    auth_fail_limit: int = field(
        default_factory=lambda: _env_int("MUSE2API_AUTH_FAIL_LIMIT", 30, min_val=0))
    webhook_allow_private: bool = field(
        default_factory=lambda: _env("MUSE2API_WEBHOOK_ALLOW_PRIVATE", "0").strip() == "1")
    ip_allowlist: str = field(
        default_factory=lambda: _env("MUSE2API_IP_ALLOWLIST", "").strip())
    ip_denylist: str = field(
        default_factory=lambda: _env("MUSE2API_IP_DENYLIST", "").strip())
    metrics_public: bool = field(
        default_factory=lambda: _env("MUSE2API_METRICS_PUBLIC", "0").strip() == "1")
    trust_proxy: bool = field(
        default_factory=lambda: _env("MUSE2API_TRUST_PROXY", "0").strip() == "1")
    trusted_proxies: str = field(
        default_factory=lambda: _env("MUSE2API_TRUSTED_PROXIES", "").strip())
    viewer_key: str = field(
        default_factory=lambda: _env("MUSE2API_VIEWER_KEY", "").strip())
    chat_cache_ttl: int = field(
        default_factory=lambda: _env_int("MUSE2API_CHAT_CACHE_TTL", 0, min_val=0, max_val=86400))
    canvas_dir: str = field(
        default_factory=lambda: _env("MUSE2API_CANVAS_DIR", "").strip())
    canvas_url: str = field(
        default_factory=lambda: _env("MUSE2API_CANVAS_URL", "").strip())
    login_import_max_sessions: int = field(
        default_factory=lambda: _env_int("MUSE2API_LOGIN_IMPORT_MAX_SESSIONS", 2, min_val=1, max_val=4))
    login_import_ttl: int = field(
        default_factory=lambda: _env_int("MUSE2API_LOGIN_IMPORT_TTL", 300, min_val=60, max_val=900))

    @property
    def data_dir(self) -> str:
        return os.path.join(self.base_dir, "data")

    @property
    def media_dir(self) -> str:
        return os.path.join(self.data_dir, "media")

    @property
    def download_dir(self) -> str:
        return os.path.join(self.data_dir, "downloads")

    @property
    def profile_dir(self) -> str:
        """生成用浏览器 profile。"""
        return os.path.join(self.profile_root, "generate")

    @property
    def accounts_file(self) -> str:
        return os.path.join(self.data_dir, "accounts.json")

    @property
    def tasks_file(self) -> str:
        return os.path.join(self.data_dir, "tasks.json")

    @property
    def api_keys_file(self) -> str:
        return os.path.join(self.data_dir, "api_keys.json")

    @property
    def webhook_file(self) -> str:
        return os.path.join(self.data_dir, "webhook.json")

    @property
    def proxies_file(self) -> str:
        return os.path.join(self.data_dir, "proxies.json")

    @property
    def analytics_file(self) -> str:
        return os.path.join(self.data_dir, "analytics.json")

    @property
    def media_meta_file(self) -> str:
        return os.path.join(self.data_dir, "media_meta.json")

    @property
    def maintenance_file(self) -> str:
        return os.path.join(self.data_dir, "maintenance.json")

    @property
    def s3_file(self) -> str:
        return os.path.join(self.data_dir, "s3.json")

    @property
    def nodes_file(self) -> str:
        return os.path.join(self.data_dir, "nodes.json")

    @property
    def templates_file(self) -> str:
        return os.path.join(self.data_dir, "templates.json")

    @property
    def resolved_canvas_dir(self) -> str:
        return self.canvas_dir or _detect_canvas_dir(self.base_dir)

    def ensure_dirs(self):
        for d in (self.base_dir, self.data_dir, self.media_dir, self.download_dir,
                  self.profile_dir):
            os.makedirs(d, exist_ok=True)


CFG = Config()
