"""Node.js sidecar process manager & bidirectional NDJSON JSON-RPC 2.0 bridge."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import uuid
from pathlib import Path
from typing import Any, Callable, Coroutine

from .config_bridge import apply_node_settings_to_config, build_node_settings
from .message_codec import (
    SessionOriginStore,
    build_message_chain,
    extract_event_payload,
)
from .renderer import AstrBotHtmlRenderer, discover_chromium, has_python_playwright

REQUIRED_NODE_PACKAGES = (
    "art-template",
    "axios",
    "chalk",
    "chokidar",
    "crypto-js",
    "jszip",
    "lodash",
    "pinyin-pro",
    "qrcode",
    "yaml",
    "zod",
)


def discover_node_executable(configured: str = "") -> str:
    """Locate a Node.js executable from config, PATH, or common install locations."""
    if configured:
        expanded = os.path.expanduser(configured)
        if os.path.isfile(expanded):
            return expanded
        resolved = shutil.which(configured)
        if resolved:
            return resolved

    found = shutil.which("node")
    if found:
        return found

    candidates: list[Path] = []
    nvm_dir = Path(os.environ.get("NVM_DIR") or (Path.home() / ".nvm")) / "versions" / "node"
    if nvm_dir.is_dir():
        for version_dir in sorted(nvm_dir.iterdir(), reverse=True):
            candidates.append(version_dir / "bin" / "node")

    candidates.extend(
        [
            Path("/usr/local/bin/node"),
            Path("/usr/bin/node"),
            Path("/opt/homebrew/bin/node"),
            Path.home() / ".volta" / "bin" / "node",
            Path.home() / ".fnm" / "current" / "bin" / "node",
            Path(r"C:\Program Files\nodejs\node.exe"),
        ]
    )
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return ""


def check_node_dependencies(plugin_root: Path) -> list[str]:
    """Return list of missing required npm packages under `plugin_root/node_modules`."""
    node_modules = plugin_root / "node_modules"
    if not node_modules.is_dir():
        return list(REQUIRED_NODE_PACKAGES)
    missing = [pkg for pkg in REQUIRED_NODE_PACKAGES if not (node_modules / pkg).exists()]
    return missing


class PhiRuntimeBridge:
    """Manages the phi-plugin Node.js worker process and bridges events/RPC with AstrBot."""

    def __init__(
        self,
        *,
        plugin_root: Path,
        data_dir: Path,
        context: Any,
        config: Any,
        logger: Any,
        astrbot_html_render: Callable[..., Coroutine[Any, Any, str]] | None = None,
        comp_mod: Any = None,
        message_chain_cls: Any = None,
    ):
        self.plugin_root = plugin_root.resolve()
        self.data_dir = data_dir.resolve()
        self.temp_dir = self.data_dir / "temp"
        self.config_dir = self.data_dir / "config"
        self.backup_dir = self.data_dir / "backup"
        self.original_ill_dir = self.data_dir / "original_ill"
        self.context = context
        self.config = config
        self.logger = logger
        self.comp_mod = comp_mod
        self.message_chain_cls = message_chain_cls

        self.origin_store = SessionOriginStore(self.data_dir / "session_origins.json")
        _, runtime = build_node_settings(config)
        self.renderer = AstrBotHtmlRenderer(
            self.temp_dir,
            chromium_path=runtime.get("chromiumPath", ""),
            astrbot_html_render=astrbot_html_render,
            logger=logger,
        )

        self.proc: asyncio.subprocess.Process | None = None
        self._stdout_task: asyncio.Task[Any] | None = None
        self._stderr_task: asyncio.Task[Any] | None = None
        self._write_lock = asyncio.Lock()
        self._lifecycle_lock = asyncio.Lock()
        self._rpc_seq = 1
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._started_event = asyncio.Event()
        self._active_events: dict[str, Any] = {}
        self._background_tasks: set[asyncio.Task[Any]] = set()

        self.state: str = "idle"  # idle | installing | starting | ready | error | stopped
        self.last_error: str = ""
        self.node_executable: str = ""
        self.node_version: str = ""
        self.bridge_status: dict[str, Any] = {}
        self.active_context_count: int = 0
        self._stderr_tail: list[str] = []
        self._stopping = False
        self._restart_attempts = 0

    @property
    def is_ready(self) -> bool:
        return self.state == "ready" and self.proc is not None and self.proc.returncode is None

    def _track_task(self, coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return task

    def _ensure_dirs(self) -> None:
        for directory in (self.data_dir, self.temp_dir, self.config_dir, self.backup_dir):
            directory.mkdir(parents=True, exist_ok=True)

    async def install_node_dependencies(self) -> tuple[bool, str]:
        """Install production Node.js dependencies using pnpm or npm."""
        _, runtime = build_node_settings(self.config)
        node_bin = discover_node_executable(runtime.get("nodeExecutable", ""))
        if not node_bin:
            return False, "未找到 Node.js，请先安装 Node.js >= 18 或在插件配置中填写 node_executable。"

        node_dir = str(Path(node_bin).parent)
        env = os.environ.copy()
        env["PATH"] = f"{node_dir}{os.pathsep}{env.get('PATH', '')}"

        pnpm_bin = shutil.which("pnpm", path=env["PATH"])
        npm_bin = shutil.which("npm", path=env["PATH"])
        registry = runtime.get("npmRegistry", "")

        if pnpm_bin and (self.plugin_root / "pnpm-lock.yaml").is_file():
            cmd = [pnpm_bin, "install", "--prod", "--frozen-lockfile", "--ignore-scripts"]
            if registry:
                cmd.extend(["--registry", registry])
        elif npm_bin:
            cmd = [npm_bin, "install", "--omit=dev", "--ignore-scripts", "--no-audit", "--no-fund"]
            if registry:
                cmd.extend(["--registry", registry])
        else:
            return False, "未找到 pnpm 或 npm，请确认 Node.js 安装完整。"

        self.state = "installing"
        self.last_error = ""
        self.logger.info(f"[phi-plugin] 正在安装 Node.js 运行依赖: {' '.join(cmd)}")
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(self.plugin_root),
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        output_bytes, _ = await proc.communicate()
        output = output_bytes.decode("utf-8", errors="replace").strip()
        if proc.returncode != 0:
            tail = "\n".join(output.splitlines()[-15:])
            msg = f"Node.js 依赖安装失败 (exit {proc.returncode}):\n{tail}"
            self.state = "error"
            self.last_error = msg
            self.logger.error(f"[phi-plugin] {msg}")
            return False, msg

        missing = check_node_dependencies(self.plugin_root)
        if missing:
            msg = f"依赖安装完成后仍缺少以下包: {', '.join(missing)}"
            self.state = "error"
            self.last_error = msg
            return False, msg

        self.logger.info("[phi-plugin] Node.js 依赖安装完成。")
        return True, "Node.js 依赖安装完成。"

    async def start(self) -> bool:
        """Start (or restart) the Node.js bridge subprocess and initialize phi-plugin."""
        async with self._lifecycle_lock:
            self._stopping = False
            self._ensure_dirs()
            settings, runtime = build_node_settings(self.config)
            self.renderer.update_chromium_path(runtime.get("chromiumPath", ""))

            node_bin = discover_node_executable(runtime.get("nodeExecutable", ""))
            if not node_bin:
                self.state = "error"
                self.last_error = "未检测到 Node.js（需要 >= 18）。请安装 Node.js 或在插件配置中指定 node_executable。"
                self.logger.error(f"[phi-plugin] {self.last_error}")
                return False
            self.node_executable = node_bin

            missing = check_node_dependencies(self.plugin_root)
            if missing:
                if runtime.get("autoInstallNodeDeps", True):
                    ok, msg = await self.install_node_dependencies()
                    if not ok:
                        return False
                else:
                    self.state = "error"
                    self.last_error = (
                        f"缺少 Node.js 运行依赖 ({', '.join(missing[:5])}...)。"
                        f"请开启 auto_install_node_deps，或运行 /phi_install，或在 {self.plugin_root} 执行 npm install --omit=dev。"
                    )
                    self.logger.error(f"[phi-plugin] {self.last_error}")
                    return False

            await self._stop_process_unlocked()

            self.state = "starting"
            self.last_error = ""
            self._stderr_tail.clear()
            self._started_event.clear()

            env = os.environ.copy()
            env.update(
                {
                    "ASTRBOT_PHI_BRIDGE": "1",
                    "PHI_DATA_DIR": str(self.data_dir),
                    "PHI_TEMP_DIR": str(self.temp_dir),
                    "PHI_CONFIG_DIR": str(self.config_dir),
                    "PHI_BACKUP_DIR": str(self.backup_dir),
                    "PHI_ORIGINAL_ILL_DIR": str(self.original_ill_dir),
                }
            )
            node_dir = str(Path(node_bin).parent)
            env["PATH"] = f"{node_dir}{os.pathsep}{env.get('PATH', '')}"

            bridge_entry = self.plugin_root / "astrbot_bridge.js"
            self.proc = await asyncio.create_subprocess_exec(
                node_bin,
                str(bridge_entry),
                cwd=str(self.plugin_root),
                env=env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=16 * 1024 * 1024,
            )

            self._stdout_task = asyncio.create_task(self._read_stdout_loop(self.proc))
            self._stderr_task = asyncio.create_task(self._read_stderr_loop(self.proc))

            try:
                await asyncio.wait_for(self._started_event.wait(), timeout=20.0)
                if self.proc is None or self.proc.returncode is not None:
                    detail = "\n".join(self._stderr_tail[-10:]) or f"exit code {getattr(self.proc, 'returncode', 'unknown')}"
                    raise RuntimeError(f"Node.js 桥接进程提前退出: {detail}")
                detected_chromium = discover_chromium(runtime.get("chromiumPath", ""))
                init_result = await self._request(
                    "initialize",
                    {
                        "rootPath": str(self.plugin_root),
                        "dataDir": str(self.data_dir),
                        "tempDir": str(self.temp_dir),
                        "renderBackend": runtime.get("renderBackend", "auto"),
                        "hasPlaywright": has_python_playwright(),
                        "chromiumPath": detected_chromium,
                        "packageVersion": "astrbot",
                        "allowPlainPrefixInPrivate": runtime.get("allowPlainPrefixInPrivate", True),
                        "blockAfterHandled": runtime.get("blockAfterHandled", True),
                        "settings": settings,
                    },
                    timeout=90.0,
                )
                self.bridge_status = init_result or {}
                self.node_version = str(self.bridge_status.get("nodeVersion") or self.node_version)
                self.state = "ready"
                self._restart_attempts = 0
                self.logger.info(
                    f"[phi-plugin] AstrBot 桥接就绪: {self.bridge_status.get('version', '')} "
                    f"(Node {self.node_version}, {self.bridge_status.get('appCount', 0)} apps, "
                    f"renderer={self.bridge_status.get('renderer')})"
                )
                return True
            except Exception as exc:
                self.state = "error"
                self.last_error = f"Phi-Plugin 桥接初始化失败: {exc}"
                self.logger.error(f"[phi-plugin] {self.last_error}")
                await self._stop_process_unlocked()
                return False

    async def reload_config(self) -> dict[str, Any]:
        """Push updated AstrBotConfig to the running Node worker."""
        settings, runtime = build_node_settings(self.config)
        self.renderer.update_chromium_path(runtime.get("chromiumPath", ""))
        if not self.is_ready:
            return {"ok": False, "reason": "not_ready"}
        detected_chromium = discover_chromium(runtime.get("chromiumPath", ""))
        runtime_payload = {
            "renderBackend": runtime.get("renderBackend", "auto"),
            "hasPlaywright": has_python_playwright(),
            "chromiumPath": detected_chromium,
            "allowPlainPrefixInPrivate": runtime.get("allowPlainPrefixInPrivate", True),
            "blockAfterHandled": runtime.get("blockAfterHandled", True),
        }
        res = await self._request("config.update", {"settings": settings, "runtime": runtime_payload}, timeout=30.0)
        if isinstance(res, dict) and isinstance(res.get("status"), dict):
            self.bridge_status = res["status"]
        return res

    async def get_status(self) -> dict[str, Any]:
        """Return combined Python + Node runtime diagnostic status."""
        if self.is_ready:
            try:
                self.bridge_status = await self._request("status", {}, timeout=10.0)
            except Exception:
                pass
        _, runtime = build_node_settings(self.config)
        return {
            "state": self.state,
            "lastError": self.last_error,
            "nodeExecutable": self.node_executable,
            "nodeVersion": self.node_version,
            "hasPlaywright": has_python_playwright(),
            "chromiumPath": discover_chromium(runtime.get("chromiumPath", "")),
            "renderBackendConfig": runtime.get("renderBackend", "auto"),
            "dataDir": str(self.data_dir),
            "missingNodePackages": check_node_dependencies(self.plugin_root),
            "bridge": self.bridge_status,
        }

    async def dispatch_event(self, event: Any) -> dict[str, Any]:
        """Dispatch an AstrMessageEvent through phi-plugin apps."""
        if not self.is_ready:
            return {"handled": False, "block": False, "state": self.state}

        event_id = uuid.uuid4().hex
        payload = extract_event_payload(event, event_id)
        self.origin_store.record(payload)

        if not payload["rawMsg"].strip() and not payload["strippedMsg"].strip() and self.active_context_count <= 0:
            return {"handled": False, "block": False}

        self._active_events[event_id] = event
        try:
            result = await self._request("event.dispatch", payload, timeout=180.0)
            return result if isinstance(result, dict) else {"handled": False, "block": False}
        finally:
            # Keep event handle briefly for trailing async replies (e.g. TapTap QR polling);
            # delayed sends after removal seamlessly fall back to context.send_message(umo).
            self._schedule_event_cleanup(event_id, delay_seconds=300.0)

    def _schedule_event_cleanup(self, event_id: str, delay_seconds: float) -> None:
        loop = asyncio.get_running_loop()
        loop.call_later(delay_seconds, self._active_events.pop, event_id, None)

    async def _send_frame(self, payload: dict[str, Any]) -> None:
        proc = self.proc
        if proc is None or proc.stdin is None or proc.returncode is not None:
            raise RuntimeError("Node.js 桥接进程未运行")
        encoded = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        async with self._write_lock:
            proc.stdin.write(encoded)
            await proc.stdin.drain()

    async def _request(self, method: str, params: dict[str, Any], timeout: float = 60.0) -> Any:
        rpc_id = self._rpc_seq
        self._rpc_seq += 1
        loop = asyncio.get_running_loop()
        future: asyncio.Future[Any] = loop.create_future()
        self._pending[rpc_id] = future
        try:
            await self._send_frame({"jsonrpc": "2.0", "id": rpc_id, "method": method, "params": params})
            return await asyncio.wait_for(future, timeout=timeout)
        finally:
            self._pending.pop(rpc_id, None)

    async def _read_stdout_loop(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout is not None
        try:
            while True:
                raw_line = await proc.stdout.readline()
                if not raw_line:
                    break
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    self.logger.debug(f"[phi-plugin][stdout] {line}")
                    continue

                if "method" not in msg and "id" in msg:
                    fut = self._pending.get(msg["id"])
                    if fut and not fut.done():
                        if "error" in msg and msg["error"] is not None:
                            err_msg = msg["error"].get("message") if isinstance(msg["error"], dict) else str(msg["error"])
                            fut.set_exception(RuntimeError(err_msg))
                        else:
                            fut.set_result(msg.get("result"))
                    continue

                method = msg.get("method")
                params = msg.get("params") or {}
                rpc_id = msg.get("id")
                if method == "bridge.started":
                    self.node_version = str(params.get("nodeVersion") or "")
                    self._started_event.set()
                    continue

                self._track_task(self._handle_node_call(method, params, rpc_id))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.logger.error(f"[phi-plugin] 读取 Node 桥接输出异常: {exc}")
        finally:
            self._started_event.set()
            for fut in list(self._pending.values()):
                if not fut.done():
                    fut.set_exception(RuntimeError("Node.js 桥接进程已退出"))
            self._pending.clear()
            if not self._stopping and self.proc is proc:
                exit_code = await proc.wait()
                self.logger.warning(f"[phi-plugin] Node.js 桥接进程意外退出 (code={exit_code})")
                if self.state == "ready":
                    self.state = "error"
                    self.last_error = f"Node.js 桥接进程意外退出 (code={exit_code})"
                    if self._restart_attempts < 3:
                        self._restart_attempts += 1
                        delay = 2.0 * self._restart_attempts
                        self.logger.info(f"[phi-plugin] {delay:.0f}s 后尝试自动重启桥接进程（第 {self._restart_attempts} 次）...")
                        self._track_task(self._delayed_restart(delay))

    async def _delayed_restart(self, delay: float) -> None:
        await asyncio.sleep(delay)
        if not self._stopping:
            await self.start()

    async def _read_stderr_loop(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stderr is not None
        try:
            while True:
                raw_line = await proc.stderr.readline()
                if not raw_line:
                    break
                text = raw_line.decode("utf-8", errors="replace").rstrip()
                if text:
                    self._stderr_tail.append(text)
                    if len(self._stderr_tail) > 50:
                        self._stderr_tail.pop(0)
                    self.logger.debug(f"[phi-node] {text}")
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    async def _handle_node_call(self, method: str, params: dict[str, Any], rpc_id: Any) -> None:
        try:
            result = await self._dispatch_host_rpc(method, params)
            if rpc_id is not None and not self._stopping and self.proc is not None and self.proc.returncode is None:
                try:
                    await self._send_frame({"jsonrpc": "2.0", "id": rpc_id, "result": result})
                except Exception:
                    pass
        except Exception as exc:
            if not self._stopping:
                self.logger.error(f"[phi-plugin] 宿主回调 {method} 失败: {exc}")
            if rpc_id is not None and not self._stopping and self.proc is not None and self.proc.returncode is None:
                try:
                    await self._send_frame(
                        {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32000, "message": str(exc)}}
                    )
                except Exception:
                    pass

    async def _dispatch_host_rpc(self, method: str, params: dict[str, Any]) -> Any:
        if method == "host.log":
            level = str(params.get("level") or "info").lower()
            if level == "warn":
                level = "warning"
            message = str(params.get("message") or "")
            log_fn = getattr(self.logger, level, self.logger.info)
            log_fn(f"[phi-plugin] {message}")
            return True

        if method == "host.stateUpdate":
            self.active_context_count = int(params.get("activeContextCount") or 0)
            return True

        if method == "host.configChanged":
            settings = params.get("settings")
            if isinstance(settings, dict):
                apply_node_settings_to_config(self.config, settings)
            return True

        if method == "host.renderHtml":
            return await self.renderer.render(params)

        if method == "host.reply":
            return await self._host_reply(params)

        if method == "host.sendPrivate":
            return await self._host_send_private(params)

        if method == "host.sendToChat":
            return await self._host_send_to_chat(params)

        if method == "host.uploadFile":
            return await self._host_upload_file(params)

        if method == "host.recall":
            return await self._host_recall(params)

        if method == "host.restart":
            self._track_task(self.start())
            return True

        raise ValueError(f"Unknown host RPC method: {method}")

    async def _cleanup_temp_files(self, paths: list[str]) -> None:
        for file_path in paths:
            try:
                if os.path.isfile(file_path):
                    os.unlink(file_path)
            except Exception:
                pass

    async def _send_chain_for_event(
        self,
        *,
        event_id: str,
        umo: str,
        chain: Any,
    ) -> dict[str, Any] | bool:
        event = self._active_events.get(event_id) if event_id else None
        sent_result: Any = None
        if event is not None and hasattr(event, "send") and callable(event.send):
            sent_result = await event.send(chain)
        elif umo and self.context is not None and hasattr(self.context, "send_message"):
            sent_result = await self.context.send_message(umo, chain)
        else:
            return False

        msg_ids: list[str] = []
        if isinstance(sent_result, dict):
            mid = sent_result.get("message_id") or sent_result.get("id")
            if mid:
                msg_ids.append(str(mid))
        elif isinstance(sent_result, (str, int)) and not isinstance(sent_result, bool):
            msg_ids.append(str(sent_result))
        return {"ok": True, "messageIds": msg_ids}

    async def _host_reply(self, params: dict[str, Any]) -> Any:
        segments = params.get("segments") or []
        quote_id = str(params.get("messageId") or "") if params.get("quote") else ""
        event_id = str(params.get("eventId") or "")
        event = self._active_events.get(event_id) if event_id else None
        platform = str(params.get("platform") or "")
        if not platform and event is not None and hasattr(event, "get_platform_name"):
            platform = str(event.get_platform_name() or "")
        sender_id = str(params.get("userId") or "")
        sender_name = str(event.get_sender_name() or "") if event is not None and hasattr(event, "get_sender_name") else ""
        chain, temp_files = build_message_chain(
            segments,
            quote_message_id=quote_id,
            platform=platform,
            sender_id=sender_id,
            sender_name=sender_name,
            comp_mod=self.comp_mod,
            message_chain_cls=self.message_chain_cls,
        )
        try:
            return await self._send_chain_for_event(
                event_id=event_id,
                umo=str(params.get("unifiedMsgOrigin") or ""),
                chain=chain,
            )
        finally:
            await self._cleanup_temp_files(temp_files)

    async def _host_send_private(self, params: dict[str, Any]) -> Any:
        user_id = str(params.get("userId") or "")
        platform = str(params.get("platform") or "")
        event_id = str(params.get("eventId") or "")
        segments = params.get("segments") or []
        chain, temp_files = build_message_chain(
            segments,
            platform=platform,
            sender_id=user_id,
            comp_mod=self.comp_mod,
            message_chain_cls=self.message_chain_cls,
        )
        try:
            event = self._active_events.get(event_id) if event_id else None
            if event is not None and hasattr(event, "is_private_chat") and event.is_private_chat():
                await event.send(chain)
                return {"ok": True}
            umo = self.origin_store.resolve_private(user_id, platform)
            if umo and self.context is not None and hasattr(self.context, "send_message"):
                await self.context.send_message(umo, chain)
                return {"ok": True}
            return False
        finally:
            await self._cleanup_temp_files(temp_files)

    async def _host_send_to_chat(self, params: dict[str, Any]) -> bool:
        target = params.get("target") or {}
        segments = params.get("segments") or []
        umo = self.origin_store.resolve_target(target)
        if not umo or self.context is None or not hasattr(self.context, "send_message"):
            return False
        chain, temp_files = build_message_chain(
            segments,
            platform=str(target.get("platform") or ""),
            comp_mod=self.comp_mod,
            message_chain_cls=self.message_chain_cls,
        )
        try:
            await self.context.send_message(umo, chain)
            return True
        finally:
            await self._cleanup_temp_files(temp_files)

    async def _host_upload_file(self, params: dict[str, Any]) -> Any:
        file_path = str(params.get("path") or "")
        filename = str(params.get("filename") or os.path.basename(file_path))
        temp = bool(params.get("temp"))
        chain, temp_files = build_message_chain(
            [{"type": "file", "path": file_path, "filename": filename, "temp": temp}],
            comp_mod=self.comp_mod,
            message_chain_cls=self.message_chain_cls,
        )
        try:
            return await self._send_chain_for_event(
                event_id=str(params.get("eventId") or ""),
                umo=str(params.get("unifiedMsgOrigin") or ""),
                chain=chain,
            )
        finally:
            await self._cleanup_temp_files(temp_files)

    async def _host_recall(self, params: dict[str, Any]) -> bool:
        event_id = str(params.get("eventId") or "")
        message_ids = params.get("messageIds") or []
        event = self._active_events.get(event_id) if event_id else None
        bot = getattr(event, "bot", None) if event is not None else None
        api = getattr(bot, "api", None) if bot is not None else None
        if api is None or not hasattr(api, "call_action"):
            return False
        recalled = False
        for mid in message_ids:
            try:
                await api.call_action("delete_msg", message_id=int(mid) if str(mid).isdigit() else mid)
                recalled = True
            except Exception:
                pass
        return recalled

    async def _stop_process_unlocked(self) -> None:
        proc, self.proc = self.proc, None
        if proc is not None and proc.returncode is None:
            try:
                await asyncio.wait_for(self._send_frame({"jsonrpc": "2.0", "id": 0, "method": "shutdown", "params": {}}), timeout=2.0)
            except Exception:
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=3.0)
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.wait()

        for task in (self._stdout_task, self._stderr_task):
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
        self._stdout_task = None
        self._stderr_task = None

    async def shutdown(self) -> None:
        """Gracefully terminate Node.js bridge, Playwright browser, and background tasks."""
        self._stopping = True
        async with self._lifecycle_lock:
            self.state = "stopped"
            await self._stop_process_unlocked()
        await self.renderer.shutdown()
        for task in list(self._background_tasks):
            if not task.done():
                task.cancel()
        if self._background_tasks:
            await asyncio.gather(*self._background_tasks, return_exceptions=True)
        self._background_tasks.clear()
        self._active_events.clear()
