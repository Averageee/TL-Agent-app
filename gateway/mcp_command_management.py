"""Managed import and sandbox execution for web-configured command MCPs.

The browser may submit arbitrary ``command``/``args`` values, but those values
never become the command stored in Hermes config.  Config points to this fixed
runner; the runner loads a root-owned specification and starts the real MCP in
a transient systemd unit with a dynamic user and a restricted mount namespace.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Callable, Iterable, Optional
import uuid


NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,48}$")
ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
PACKAGE_RE = re.compile(r"^(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*$", re.I)
EXACT_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")
MAX_IMPORT_ENTRIES = 10
MAX_JSON_BYTES = 256_000
MAX_ARGS = 128
MAX_ARG_BYTES = 8_192
MAX_ENV_VALUE_BYTES = 32_768


class CommandMcpError(ValueError):
    def __init__(self, message: str, code: str = "invalid_command_mcp"):
        super().__init__(message)
        self.code = code


def _hermes_home() -> Path:
    from hermes_cli.config import get_hermes_home

    return get_hermes_home()


def _store_root() -> Path:
    return Path(os.getenv("HERMES_MCP_COMMAND_STORE") or (_hermes_home() / "mcp-command"))


def _runtime_root() -> Path:
    configured = os.getenv("HERMES_MCP_RUNTIME_ROOT")
    if configured:
        return Path(configured)
    if os.name == "posix":
        return Path("/usr/local/lib/agent-deploy/mcp-managed")
    return _store_root() / "runtime"


def _atomic_json(path: Path, data: Any, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def parse_import_document(raw: Any) -> dict[str, dict[str, Any]]:
    if isinstance(raw, str):
        if len(raw.encode("utf-8")) > MAX_JSON_BYTES:
            raise CommandMcpError("MCP 配置超过 256 KB", "config_too_large")
        try:
            document = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise CommandMcpError(f"JSON 格式错误：{exc.msg}", "invalid_json") from exc
    elif isinstance(raw, dict):
        document = raw
    else:
        raise CommandMcpError("配置必须是 JSON 对象或 JSON 文本", "invalid_json")

    servers = document.get("mcpServers")
    if not isinstance(servers, dict) or not servers:
        raise CommandMcpError("配置必须包含非空的 mcpServers 对象", "missing_mcp_servers")
    if len(servers) > MAX_IMPORT_ENTRIES:
        raise CommandMcpError(f"一次最多导入 {MAX_IMPORT_ENTRIES} 个 MCP", "too_many_servers")

    normalized: dict[str, dict[str, Any]] = {}
    for raw_name, raw_entry in servers.items():
        name = str(raw_name or "").strip()
        if not NAME_RE.fullmatch(name):
            raise CommandMcpError(f"MCP 名称不合法：{name!r}", "invalid_name")
        if not isinstance(raw_entry, dict):
            raise CommandMcpError(f"MCP {name} 的配置必须是对象", "invalid_entry")
        command = str(raw_entry.get("command") or "").strip()
        if not command or "\x00" in command or len(command.encode("utf-8")) > 2_048:
            raise CommandMcpError(f"MCP {name} 缺少合法 command", "invalid_command")
        raw_args = raw_entry.get("args", [])
        if not isinstance(raw_args, list) or len(raw_args) > MAX_ARGS:
            raise CommandMcpError(f"MCP {name} 的 args 必须是数组且不超过 {MAX_ARGS} 项", "invalid_args")
        args: list[str] = []
        for value in raw_args:
            if not isinstance(value, (str, int, float, bool)):
                raise CommandMcpError(f"MCP {name} 的 args 只能包含标量", "invalid_args")
            text = str(value)
            if "\x00" in text or len(text.encode("utf-8")) > MAX_ARG_BYTES:
                raise CommandMcpError(f"MCP {name} 包含非法或过长参数", "invalid_args")
            args.append(text)
        raw_env = raw_entry.get("env", {})
        if raw_env is None:
            raw_env = {}
        if not isinstance(raw_env, dict):
            raise CommandMcpError(f"MCP {name} 的 env 必须是对象", "invalid_env")
        env: dict[str, str] = {}
        for raw_key, raw_value in raw_env.items():
            key = str(raw_key or "")
            if not ENV_NAME_RE.fullmatch(key) or not isinstance(raw_value, (str, int, float, bool)):
                raise CommandMcpError(f"MCP {name} 包含非法环境变量", "invalid_env")
            value = str(raw_value)
            if "\x00" in value or len(value.encode("utf-8")) > MAX_ENV_VALUE_BYTES:
                raise CommandMcpError(f"MCP {name} 的环境变量 {key} 非法或过长", "invalid_env")
            env[key] = value
        cwd = str(raw_entry.get("cwd") or "").strip()
        if cwd and ("\x00" in cwd or not Path(cwd).is_absolute()):
            raise CommandMcpError(f"MCP {name} 的 cwd 必须是绝对路径", "invalid_cwd")
        normalized[name] = {"command": command, "args": args, "env": env, "cwd": cwd}
    return normalized


def _split_package_spec(value: str) -> tuple[str, str]:
    value = value.strip()
    if value.startswith("@"):
        slash = value.find("/")
        marker = value.rfind("@")
        if slash <= 1 or marker <= slash:
            return value, ""
        return value[:marker], value[marker + 1 :]
    if "@" not in value:
        return value, ""
    package, version = value.rsplit("@", 1)
    return package, version


def _parse_simple_npx(args: list[str]) -> tuple[str, str, list[str]]:
    index = 0
    while index < len(args) and args[index] in {"-y", "--yes", "--quiet", "-q"}:
        index += 1
    if index >= len(args) or args[index].startswith("-"):
        raise CommandMcpError(
            "npx 导入需使用 npx [-y] <package> [args] 形式",
            "unsupported_npx_shape",
        )
    package, version = _split_package_spec(args[index])
    if not PACKAGE_RE.fullmatch(package):
        raise CommandMcpError("npx 包名不合法", "invalid_package")
    if version and not EXACT_VERSION_RE.fullmatch(version):
        raise CommandMcpError("npm 包版本必须是精确版本号", "invalid_package_version")
    return package, version, args[index + 1 :]


def _default_npm_version(package: str) -> str:
    npm = shutil.which("npm")
    if not npm:
        raise CommandMcpError("服务器未安装 npm，无法解析包版本", "npm_unavailable")
    try:
        proc = subprocess.run(
            [npm, "view", package, "version", "--json"],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CommandMcpError(f"解析 npm 版本失败：{exc}", "npm_resolve_failed") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "npm view failed").strip().splitlines()[-1]
        raise CommandMcpError(f"解析 npm 版本失败：{detail[:240]}", "npm_resolve_failed")
    try:
        loaded = json.loads(proc.stdout)
    except json.JSONDecodeError:
        loaded = proc.stdout.strip().strip('"')
    version = loaded[-1] if isinstance(loaded, list) and loaded else loaded
    version = str(version or "").strip()
    if not EXACT_VERSION_RE.fullmatch(version):
        raise CommandMcpError("npm 返回了非精确版本", "npm_resolve_failed")
    return version


def _path_candidates(entry: dict[str, Any]) -> list[str]:
    candidates: list[str] = []
    command = entry["command"]
    if Path(command).is_absolute():
        candidates.append(command)
    if entry.get("cwd"):
        candidates.append(entry["cwd"])
    for value in entry.get("args", []):
        if value.startswith("/"):
            candidates.append(value)
    return list(dict.fromkeys(candidates))


def _fingerprint(entry: dict[str, Any]) -> str:
    encoded = json.dumps(entry, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def prepare_entries(
    raw: Any,
    *,
    existing_servers: Optional[dict[str, Any]] = None,
    npm_version_resolver: Callable[[str], str] = _default_npm_version,
) -> list[dict[str, Any]]:
    existing_servers = existing_servers or {}
    prepared: list[dict[str, Any]] = []
    for name, entry in parse_import_document(raw).items():
        item = dict(entry)
        item["name"] = name
        item["kind"] = "command"
        item["warnings"] = ["该 MCP 将在隔离环境中执行第三方代码并可访问网络"]
        if Path(entry["command"]).name.lower() in {"npx", "npx.cmd"}:
            package, version, tail = _parse_simple_npx(entry["args"])
            resolved_version = version or npm_version_resolver(package)
            item.update({
                "kind": "npm",
                "package": package,
                "resolved_version": resolved_version,
                "package_spec": f"{package}@{resolved_version}",
                "package_args": tail,
            })
            if not version:
                item["warnings"].append(f"未指定版本，已解析并固定为 {resolved_version}")
        item["requested_paths"] = _path_candidates(entry)
        item["fingerprint"] = _fingerprint(item)
        current = existing_servers.get(name)
        item["operation"] = "update" if current is not None else "create"
        if current is not None:
            managed = bool(isinstance(current, dict) and (
                current.get("web_managed_command") or current.get("url")
            ))
            if not managed:
                item["blocked_reason"] = "同名 MCP 由运维或数据库模块管理，不能从网页覆盖"
        prepared.append(item)
    return prepared


def prepare_batch(
    raw: Any,
    *,
    existing_servers: Optional[dict[str, Any]] = None,
    npm_version_resolver: Callable[[str], str] = _default_npm_version,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Prepare each server independently so one bad entry does not block a batch."""
    if isinstance(raw, str):
        if len(raw.encode("utf-8")) > MAX_JSON_BYTES:
            raise CommandMcpError("MCP 配置超过 256 KB", "config_too_large")
        try:
            document = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise CommandMcpError(f"JSON 格式错误：{exc.msg}", "invalid_json") from exc
    elif isinstance(raw, dict):
        document = raw
    else:
        raise CommandMcpError("配置必须是 JSON 对象或 JSON 文本", "invalid_json")
    servers = document.get("mcpServers")
    if not isinstance(servers, dict) or not servers:
        raise CommandMcpError("配置必须包含非空的 mcpServers 对象", "missing_mcp_servers")
    if len(servers) > MAX_IMPORT_ENTRIES:
        raise CommandMcpError(f"一次最多导入 {MAX_IMPORT_ENTRIES} 个 MCP", "too_many_servers")

    prepared: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    for raw_name, raw_entry in servers.items():
        name = str(raw_name or "").strip()
        try:
            prepared.extend(prepare_entries(
                {"mcpServers": {raw_name: raw_entry}},
                existing_servers=existing_servers,
                npm_version_resolver=npm_version_resolver,
            ))
        except CommandMcpError as exc:
            errors.append({"name": name, "code": exc.code, "message": str(exc)})
    return prepared, errors


def public_preview(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": item["name"],
        "command": item["command"],
        "args": list(item["args"]),
        "env_keys": sorted(item["env"]),
        "cwd": item["cwd"],
        "kind": item["kind"],
        "package": item.get("package", ""),
        "resolved_version": item.get("resolved_version", ""),
        "requested_paths": list(item["requested_paths"]),
        "warnings": list(item["warnings"]),
        "fingerprint": item["fingerprint"],
        "operation": item["operation"],
        "blocked_reason": item.get("blocked_reason", ""),
    }


def _project_roots() -> tuple[Path, Path]:
    app = Path(os.getenv("HERMES_APP_ROOT") or "/data/project/ai/app")
    web = Path(os.getenv("HERMES_WEB_ROOT") or "/data/project/ai/web")
    return app, web


def _contains(parent: Path, child: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def validate_grants(raw_grants: Any) -> list[dict[str, str]]:
    if raw_grants is None:
        return []
    if not isinstance(raw_grants, list) or len(raw_grants) > 32:
        raise CommandMcpError("文件授权必须是最多 32 项的数组", "invalid_file_grants")
    app_root, web_root = _project_roots()
    home = _hermes_home().resolve()
    denied = [
        home,
        (app_root / ".env").resolve(),
        Path("/root"),
        Path("/etc"),
        Path("/usr/local/lib/agent-deploy/backups"),
    ]
    normalized: list[dict[str, str]] = []
    for raw in raw_grants:
        if not isinstance(raw, dict):
            raise CommandMcpError("文件授权项必须是对象", "invalid_file_grants")
        path_text = str(raw.get("path") or "").strip()
        mode = str(raw.get("mode") or "ro").strip().lower()
        if mode not in {"ro", "rw"} or not path_text or not Path(path_text).is_absolute():
            raise CommandMcpError("文件授权必须包含绝对路径和 ro/rw 模式", "invalid_file_grants")
        path = Path(path_text).resolve(strict=False)
        if any(_contains(path, target) or _contains(target, path) for target in denied):
            raise CommandMcpError(f"永久禁止授权路径：{path}", "forbidden_file_grant")
        if mode == "rw" and (_contains(app_root.resolve(), path) or _contains(web_root.resolve(), path)):
            raise CommandMcpError("后端和前端源码最多只能授予只读权限", "forbidden_file_grant")
        normalized.append({"path": str(path), "mode": mode})
    return normalized


def _safe_server_name(name: str) -> str:
    if not NAME_RE.fullmatch(name):
        raise CommandMcpError("非法 MCP 名称", "invalid_name")
    return name


@dataclass
class StagedCommandMcp:
    name: str
    root: Path
    spec_path: Path
    env_path: Path
    runtime_dir: Optional[Path]
    public: dict[str, Any]

    def runtime_config(self) -> dict[str, Any]:
        store_root = self.root.parents[1]
        return {
            "command": sys.executable,
            "args": [str(Path(__file__).resolve()), "run", "--spec", str(self.spec_path)],
            "env": {"HERMES_MCP_COMMAND_STORE": str(store_root)},
            "enabled": True,
            "connect_timeout": 20,
            "web_managed_command": True,
            "command_summary": self.public.get("command_summary", ""),
            "resolved_package": self.public.get("resolved_package", ""),
            "file_grants": self.public.get("file_grants", []),
            "env_keys": self.public.get("env_keys", []),
        }


@dataclass
class PromotionBackup:
    store: Optional[Path] = None
    runtime: Optional[Path] = None


class CommandMcpStore:
    def __init__(self, root: Optional[Path] = None, runtime_root: Optional[Path] = None):
        self.root = Path(root or _store_root())
        self.runtime_root = Path(runtime_root or _runtime_root())

    def server_root(self, name: str) -> Path:
        return self.root / "servers" / _safe_server_name(name)

    def stage(self, item: dict[str, Any], grants: Any) -> StagedCommandMcp:
        name = _safe_server_name(item["name"])
        normalized_grants = validate_grants(grants)
        stage_root = self.root / "staging" / f"{name}-{uuid.uuid4().hex}"
        stage_root.mkdir(parents=True, mode=0o700)
        os.chmod(stage_root, 0o700)
        env_path = stage_root / "env.json"
        _atomic_json(env_path, item.get("env", {}), 0o600)
        runtime_dir: Optional[Path] = None
        sandbox_command = item["command"]
        sandbox_args = list(item["args"])
        if item.get("kind") == "npm":
            self.runtime_root.mkdir(parents=True, exist_ok=True)
            runtime_dir = self.runtime_root / f".staging-{name}-{uuid.uuid4().hex}"
            self._install_npm(item, runtime_dir)
            package_json = runtime_dir / "node_modules" / item["package"] / "package.json"
            try:
                package_meta = json.loads(package_json.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise CommandMcpError(f"已安装 npm 包缺少有效 package.json：{exc}", "npm_install_failed") from exc
            bin_meta = package_meta.get("bin")
            if isinstance(bin_meta, str):
                bin_name = item["package"].split("/")[-1]
            elif isinstance(bin_meta, dict) and bin_meta:
                preferred = item["package"].split("/")[-1]
                bin_name = preferred if preferred in bin_meta else str(next(iter(bin_meta)))
            else:
                raise CommandMcpError("npm 包没有可执行 bin", "npm_install_failed")
            sandbox_command = f"/opt/mcp-runtime/node_modules/.bin/{bin_name}"
            sandbox_args = list(item.get("package_args") or [])
        else:
            resolved = shutil.which(item["command"]) if not Path(item["command"]).is_absolute() else item["command"]
            if not resolved:
                raise CommandMcpError(f"服务器找不到命令：{item['command']}", "command_not_found")
            sandbox_command = str(Path(resolved).resolve())

        spec = {
            "name": name,
            "command": sandbox_command,
            "args": sandbox_args,
            "cwd": item.get("cwd") or ("/opt/mcp-runtime" if runtime_dir else "/"),
            "env_path": str(env_path),
            "runtime_dir": str(runtime_dir) if runtime_dir else "",
            "file_grants": normalized_grants,
        }
        spec_path = stage_root / "spec.json"
        _atomic_json(spec_path, spec, 0o600)
        summary = item.get("package_spec") or (
            f"{Path(item['command']).name}（{len(item['args'])} 个参数）"
        )
        public = {
            "command_summary": summary[:240],
            "resolved_package": item.get("package_spec", ""),
            "file_grants": normalized_grants,
            "env_keys": sorted(item.get("env", {})),
        }
        return StagedCommandMcp(name, stage_root, spec_path, env_path, runtime_dir, public)

    def _install_npm(self, item: dict[str, Any], runtime_dir: Path) -> None:
        npm = shutil.which("npm")
        if not npm:
            raise CommandMcpError("服务器未安装 npm", "npm_unavailable")
        runtime_dir.mkdir(parents=True, mode=0o755)
        _atomic_json(runtime_dir / "package.json", {
            "name": f"hermes-mcp-{item['name']}",
            "private": True,
            "dependencies": {item["package"]: item["resolved_version"]},
        }, 0o644)
        try:
            proc = subprocess.run(
                [npm, "install", "--omit=dev", "--ignore-scripts", "--no-audit", "--no-fund"],
                cwd=runtime_dir,
                capture_output=True,
                text=True,
                timeout=180,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise CommandMcpError(f"npm 安装失败：{exc}", "npm_install_failed") from exc
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "npm install failed").strip().splitlines()[-1]
            raise CommandMcpError(f"npm 安装失败：{detail[:240]}", "npm_install_failed")

    def discard(self, staged: StagedCommandMcp) -> None:
        if staged.root.exists():
            shutil.rmtree(staged.root)
        if staged.runtime_dir and staged.runtime_dir.exists():
            shutil.rmtree(staged.runtime_dir)

    def promote(self, staged: StagedCommandMcp) -> tuple[dict[str, Any], PromotionBackup]:
        final_root = self.server_root(staged.name)
        final_runtime = self.runtime_root / staged.name
        backup = PromotionBackup()
        final_root.parent.mkdir(parents=True, exist_ok=True)
        if final_root.exists():
            backup.store = final_root.with_name(f".{final_root.name}.rollback-{uuid.uuid4().hex}")
            final_root.replace(backup.store)
        if final_runtime.exists():
            backup.runtime = final_runtime.with_name(f".{final_runtime.name}.rollback-{uuid.uuid4().hex}")
            final_runtime.replace(backup.runtime)
        if staged.runtime_dir and staged.runtime_dir.exists():
            staged.runtime_dir.replace(final_runtime)
        staged.root.replace(final_root)
        spec_path = final_root / "spec.json"
        env_path = final_root / "env.json"
        runtime_dir = final_runtime
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        spec["env_path"] = str(env_path)
        spec["runtime_dir"] = str(runtime_dir) if runtime_dir.exists() else ""
        _atomic_json(spec_path, spec, 0o600)
        promoted = StagedCommandMcp(
            staged.name,
            final_root,
            spec_path,
            env_path,
            runtime_dir if runtime_dir.exists() else None,
            staged.public,
        )
        return promoted.runtime_config(), backup

    def rollback(self, name: str, backup: PromotionBackup) -> None:
        final_root = self.server_root(name)
        if final_root.exists():
            shutil.rmtree(final_root)
        final_runtime = self.runtime_root / _safe_server_name(name)
        if final_runtime.exists():
            shutil.rmtree(final_runtime)
        if backup.store and backup.store.exists():
            backup.store.replace(final_root)
        if backup.runtime and backup.runtime.exists():
            backup.runtime.replace(final_runtime)

    def finish(self, backup: PromotionBackup) -> None:
        for path in (backup.store, backup.runtime):
            if path and path.exists():
                shutil.rmtree(path)

    def remove(self, name: str) -> None:
        root = self.server_root(name)
        if root.exists():
            shutil.rmtree(root)
        runtime = self.runtime_root / _safe_server_name(name)
        if runtime.exists():
            shutil.rmtree(runtime)

    def read_spec(self, name: str) -> dict[str, Any]:
        path = self.server_root(name) / "spec.json"
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise CommandMcpError("命令 MCP 的运行配置不可用", "managed_spec_unavailable") from exc
        if not isinstance(loaded, dict):
            raise CommandMcpError("命令 MCP 的运行配置不可用", "managed_spec_unavailable")
        return loaded

    def set_grants(self, name: str, grants: Any) -> dict[str, Any]:
        path = self.server_root(name) / "spec.json"
        old = self.read_spec(name)
        updated = dict(old)
        updated["file_grants"] = validate_grants(grants)
        _atomic_json(path, updated, 0o600)
        return old

    def restore_spec(self, name: str, spec: dict[str, Any]) -> None:
        _atomic_json(self.server_root(name) / "spec.json", spec, 0o600)

    def pending_path(self) -> Path:
        return self.root / "pending-access.json"

    def read_pending(self) -> list[dict[str, str]]:
        try:
            loaded = json.loads(self.pending_path().read_text(encoding="utf-8"))
            return loaded if isinstance(loaded, list) else []
        except (OSError, json.JSONDecodeError):
            return []

    def record_pending(self, name: str, path: str) -> None:
        if not NAME_RE.fullmatch(name) or not Path(path).is_absolute():
            return
        items = self.read_pending()
        entry = {"name": name, "path": str(Path(path)), "mode": "ro"}
        if entry not in items:
            items.append(entry)
            _atomic_json(self.pending_path(), items[-200:], 0o600)

    def clear_pending(self, name: str, path: str) -> None:
        items = [item for item in self.read_pending() if not (
            item.get("name") == name and item.get("path") == path
        )]
        _atomic_json(self.pending_path(), items, 0o600)


def _systemd_property(name: str, value: str) -> list[str]:
    return ["--property", f"{name}={value}"]


def build_systemd_run_argv(spec: dict[str, Any], *, spec_path: Path) -> list[str]:
    if os.name != "posix" or not Path("/run/systemd/system").exists():
        raise CommandMcpError("命令 MCP 沙箱要求 systemd", "sandbox_unavailable")
    systemd_run = shutil.which("systemd-run") or "/usr/bin/systemd-run"
    executor = Path(__file__).with_name("mcp_sandbox_exec.py").resolve()
    node_path = shutil.which("node")
    node = Path(node_path).resolve() if node_path else None
    node_root = node.parent.parent if node and node.is_file() else None
    argv = [systemd_run, "--quiet", "--pipe", "--wait", "--collect", "--service-type=exec"]
    properties = {
        "DynamicUser": "yes",
        "NoNewPrivileges": "yes",
        "PrivateTmp": "yes",
        "PrivateDevices": "yes",
        "ProtectHome": "yes",
        "ProtectSystem": "strict",
        "ProtectKernelTunables": "yes",
        "ProtectKernelModules": "yes",
        "ProtectControlGroups": "yes",
        "ProtectClock": "yes",
        "ProtectHostname": "yes",
        "RestrictSUIDSGID": "yes",
        "RestrictRealtime": "yes",
        "LockPersonality": "yes",
        "RemoveIPC": "yes",
        "CapabilityBoundingSet": "",
        "AmbientCapabilities": "",
        "RestrictAddressFamilies": "AF_UNIX AF_INET AF_INET6",
        "MemoryMax": "512M",
        "TasksMax": "64",
        "TimeoutStopSec": "15",
        "Environment": "HOME=/tmp LANG=C.UTF-8 PATH=/opt/hermes-node/bin:/opt/mcp-runtime/node_modules/.bin:/usr/local/bin:/usr/bin:/bin",
        "InaccessiblePaths": "/data /root /var/lib /var/log /var/backups /usr/local/lib/agent-deploy",
        "TemporaryFileSystem": "/etc:ro",
        "LoadCredential": f"mcp-env:{spec['env_path']}",
        "BindReadOnlyPaths": f"{executor}:/opt/mcp-sandbox-exec.py",
    }
    for key, value in properties.items():
        argv.extend(_systemd_property(key, value))
    for safe_path in ("/etc/resolv.conf", "/etc/hosts", "/etc/nsswitch.conf", "/etc/ssl"):
        if Path(safe_path).exists():
            argv.extend(_systemd_property("BindReadOnlyPaths", f"{safe_path}:{safe_path}"))
    if node_root and node_root.is_dir():
        argv.extend(_systemd_property("BindReadOnlyPaths", f"{node_root}:/opt/hermes-node"))
    runtime_dir = str(spec.get("runtime_dir") or "")
    if runtime_dir:
        argv.extend(_systemd_property("BindReadOnlyPaths", f"{runtime_dir}:/opt/mcp-runtime"))
    for grant in validate_grants(spec.get("file_grants")):
        directive = "BindPaths" if grant["mode"] == "rw" else "BindReadOnlyPaths"
        argv.extend(_systemd_property(directive, grant["path"]))
    argv.extend(_systemd_property("WorkingDirectory", str(spec.get("cwd") or "/")))
    argv.extend(["--", "/usr/bin/python3", "/opt/mcp-sandbox-exec.py", "--", spec["command"], *spec.get("args", [])])
    return argv


def run_spec(spec_path: Path) -> int:
    try:
        resolved = spec_path.resolve(strict=True)
        store = _store_root().resolve()
        resolved.relative_to(store)
        spec = json.loads(resolved.read_text(encoding="utf-8"))
        if not isinstance(spec, dict):
            raise CommandMcpError("沙箱配置不是对象", "invalid_sandbox_spec")
        argv = build_systemd_run_argv(spec, spec_path=resolved)
    except (OSError, json.JSONDecodeError, CommandMcpError, ValueError) as exc:
        print(f"command MCP runner rejected spec: {exc}", file=sys.stderr)
        return 2
    os.execv(argv[0], argv)
    return 126


_DENIED_PATH_RE = re.compile(
    r"(?:EACCES|Permission denied|permission denied)[^\n]*?(/[^\s:'\"<>]+)",
    re.I,
)


def record_permission_denial(server_name: str, error_text: str) -> Optional[str]:
    try:
        from hermes_cli.config import load_config

        server = ((load_config() or {}).get("mcp_servers") or {}).get(server_name)
        if not isinstance(server, dict) or not server.get("web_managed_command"):
            return None
    except Exception:
        return None
    match = _DENIED_PATH_RE.search(str(error_text or ""))
    if not match:
        return None
    path = match.group(1).rstrip(".,;)")
    try:
        validate_grants([{"path": path, "mode": "ro"}])
    except CommandMcpError:
        return None
    CommandMcpStore().record_pending(server_name, path)
    return path


def redact_managed_secrets(server_name: str, text: str) -> str:
    """Remove imported env values from managed MCP output without exposing them."""
    if not NAME_RE.fullmatch(str(server_name or "")):
        return text
    path = CommandMcpStore().server_root(server_name) / "env.json"
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return text
    redacted = str(text)
    if isinstance(loaded, dict):
        for value in loaded.values():
            secret = str(value or "")
            if secret:
                redacted = redacted.replace(secret, "[REDACTED]")
    return redacted


def _main(argv: Optional[list[str]] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    run = sub.add_parser("run")
    run.add_argument("--spec", required=True)
    args = parser.parse_args(argv)
    if args.action == "run":
        return run_spec(Path(args.spec))
    return 2


if __name__ == "__main__":
    raise SystemExit(_main())
