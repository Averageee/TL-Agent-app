"""多用户隔离:把当前会话的 user_id 解析为操作系统用户 + 工作区。

设计要点(详见 MULTI_USER_ISOLATION_IMPLEMENTATION.zh-CN.md):
  * 总开关 ``multiuser.enabled`` 默认关闭。关闭时本模块的入口
    ``resolve_runtime_user()`` 返回 ``None``,所有调用方据此走原有单用户路径,
    行为与改造前完全一致(CLI / cron / 单用户部署不受任何影响)。
  * 安全边界是操作系统用户(uid),不是软件路径检查。工作目录锚定只是 UX。
  * 当前用户从会话 ContextVar ``HERMES_SESSION_USER_ID`` 读取
    (``gateway/session_context.py``),无需新增参数穿透调用栈。

唯一对外入口:``resolve_runtime_user()``。
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple

# 合法 user_id 白名单:防止把任意字符串拼进系统用户名 / 路径(防注入)。
# 注意:这只是防注入,不能替代接入层鉴权 —— user_id 必须由服务端签发。
_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# 切换执行身份的命令模板默认值。``{user}`` 会被替换成目标系统用户名。
# 默认走 sudo 非交互(-n):sudoers 配错时命令立即失败而非挂起。
# 可在 config.yaml 的 multiuser.switch_user_command 覆盖(例如改用 runuser)。
_DEFAULT_SWITCH_CMD: Tuple[str, ...] = ("sudo", "-n", "-u", "{user}", "--")


@dataclass(frozen=True)
class RuntimeUser:
    """一个已解析的运行期用户:会话 id → 系统用户 + 工作区。"""

    user_id: str            # 会话用户 id(来自前端登录身份)
    os_user: str            # 系统用户名,如 "hermes_u42"
    workspace: Path         # 该用户工作区,如 /data/users/u42
    switch_cmd: Tuple[str, ...]  # 身份切换命令模板

    def wrap_args(self, args: list) -> list:
        """把待执行命令包成"以该系统用户身份运行"。

        例:["bash","-c","..."] → ["sudo","-n","-u","hermes_u42","--","bash","-c","..."]
        这是真正的安全边界 —— 进程以目标 uid 运行,内核拒绝它访问他人 700 目录。
        """
        prefix = [tok.replace("{user}", self.os_user) for tok in self.switch_cmd]
        return prefix + list(args)

    def confine_cwd(self, cwd: str) -> str:
        """工作目录锚定:cwd 不在工作区内时拉回工作区根。

        这是 UX(让用户从自己目录起步),不是安全边界 —— 安全靠 OS 权限。
        """
        try:
            ws = self.workspace.resolve()
            if cwd:
                p = Path(cwd).resolve()
                if ws == p or ws in p.parents:
                    return str(p)
        except Exception:
            pass
        return str(self.workspace)


# ── 自动建用户 ──────────────────────────────────────────────────────
# 首次见到某工号、且其工作区尚不存在时,经 sudo 调用受限的建用户脚本
# (/usr/local/sbin/hermes-provision-user),幂等地建好 hermes_<id> + 工作区。
# 进程内缓存:每个工号最多触发一次,避免每条命令都 sudo。
_PROVISION_SCRIPT = "/usr/local/sbin/hermes-provision-user"
_provisioned: set = set()


def _ensure_provisioned(ru: "RuntimeUser") -> None:
    """确保该用户的系统账户 + 工作区已就绪。失败不抛(后续命令会自然报错)。"""
    if ru.user_id in _provisioned:
        return
    _provisioned.add(ru.user_id)  # 不论成败只尝试一次,避免 sudo 风暴
    try:
        if ru.workspace.is_dir():
            return
        subprocess.run(
            ["sudo", "-n", _PROVISION_SCRIPT, ru.user_id],
            check=False,
            capture_output=True,
            timeout=15,
        )
    except Exception:
        pass


def _load_multiuser_config() -> dict:
    """读取 config.yaml 的 ``multiuser`` 段。任何失败都视为未配置(返回空)。"""
    try:
        from hermes_cli.config import load_config

        cfg = load_config() or {}
        section = cfg.get("multiuser") or {}
        return section if isinstance(section, dict) else {}
    except Exception:
        return {}


def is_enabled() -> bool:
    """多用户隔离总开关。默认 False。"""
    return bool(_load_multiuser_config().get("enabled"))


def resolve_runtime_user() -> Optional[RuntimeUser]:
    """改造的统一入口。

    读取当前会话的 user_id,映射出系统用户 + 工作区。

    返回 ``None`` 表示"不启用隔离"(总开关关、无会话用户、或 id 非法),
    调用方**必须**在 ``None`` 时按原有单用户路径执行 —— 这是不破坏现有行为的保证。
    """
    cfg = _load_multiuser_config()
    if not cfg.get("enabled"):
        return None

    # 解析"当前用户"的身份来源,按优先级:
    #   1) HERMES_SESSION_USER_ID —— 消息网关路径(Telegram 等)会设置,值是平台用户 id;
    #   2) HERMES_SESSION_KEY     —— OpenAI 兼容 API 服务器路径不设 user_id,但会把
    #      X-Hermes-Session-Key 写进这里。自定义前端按"每用户一个 session_key"分配时,
    #      它就是稳定的用户身份。
    # 两者都为空(CLI / cron)→ 返回 None → 走单用户路径。
    #
    # 约定:作为用户身份的值必须是文件系统安全的标识([A-Za-z0-9_-],≤64)。
    # 前端发送的 X-Hermes-Session-Key 请用 "u42" / "user_42" 这类干净值,
    # 不要用带冒号的复合 key。不满足 _SAFE_ID 的一律不隔离(防注入)。
    try:
        from gateway.session_context import get_session_env

        uid = (get_session_env("HERMES_SESSION_USER_ID", "") or "").strip()
        if not uid:
            uid = (get_session_env("HERMES_SESSION_KEY", "") or "").strip()
    except Exception:
        uid = ""

    return resolve_runtime_user_for_id(uid)


def resolve_runtime_user_for_id(uid: str) -> Optional[RuntimeUser]:
    """把服务端已验证的用户 id 映射为运行用户，供上传等非 Agent 请求复用。"""
    cfg = _load_multiuser_config()
    uid = str(uid or "").strip()
    if not cfg.get("enabled") or not uid or not _SAFE_ID.match(uid):
        return None

    workspace_root = Path(cfg.get("workspace_root", "/data/users"))
    os_user_prefix = str(cfg.get("os_user_prefix", "hermes_"))

    switch_cmd = cfg.get("switch_user_command")
    if isinstance(switch_cmd, (list, tuple)) and switch_cmd:
        switch_cmd = tuple(str(t) for t in switch_cmd)
    else:
        switch_cmd = _DEFAULT_SWITCH_CMD

    ru = RuntimeUser(
        user_id=uid,
        os_user=f"{os_user_prefix}{uid}",
        workspace=workspace_root / uid,
        switch_cmd=switch_cmd,
    )
    _ensure_provisioned(ru)
    return ru
