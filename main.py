"""AstrBot entry point for Phi-Plugin (Phigros score query & entertainment)."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, StarTools

from .astrbot_phi.bridge import PhiRuntimeBridge


def _resolve_plugin_data_dir(plugin_root: Path) -> Path:
    """Resolve AstrBot plugin data directory via StarTools with safe fallback."""
    try:
        data_dir = StarTools.get_data_dir()
        if data_dir is not None:
            return Path(data_dir)
    except TypeError:
        try:
            data_dir = StarTools.get_data_dir("astrbot_plugin_phi")
            if data_dir is not None:
                return Path(data_dir)
        except Exception:
            pass
    except Exception:
        pass
    return plugin_root / "data"


class PhiPlugin(Star):
    """Phi-Plugin for AstrBot."""

    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self.plugin_root = Path(__file__).resolve().parent
        self.data_dir = _resolve_plugin_data_dir(self.plugin_root)
        self.bridge = PhiRuntimeBridge(
            plugin_root=self.plugin_root,
            data_dir=self.data_dir,
            context=context,
            config=config,
            logger=logger,
            astrbot_html_render=getattr(self, "html_render", None),
        )
        self._startup_task: asyncio.Task[Any] | None = None

    async def initialize(self) -> None:
        """Start the phi-plugin Node.js runtime asynchronously without blocking AstrBot boot."""
        if self._startup_task is None or self._startup_task.done():
            self._startup_task = asyncio.create_task(self.bridge.start())

    def _looks_like_phi_command(self, text: str) -> bool:
        stripped = (text or "").strip()
        if not stripped:
            return False
        cmdhead = str(self.config.get("cmdhead", "phi") or "").strip()
        heads = ["phi", "pgr", "PGR", "屁股肉"]
        if cmdhead and cmdhead not in heads:
            heads.append(re.escape(cmdhead))
        pattern = rf"^[#/\u6760\u521a\u94a2\u7eb2]?(?:{'|'.join(heads)})(?:\s|$|[a-zA-Z0-9\u4e00-\u9fff])"
        return bool(re.match(pattern, stripped, re.IGNORECASE))

    @filter.event_message_type(filter.EventMessageType.ALL, priority=10)
    async def on_message(self, event: AstrMessageEvent):
        """Route incoming messages to the phi-plugin runtime (commands, contexts, and games)."""
        if self._startup_task is None:
            self._startup_task = asyncio.create_task(self.bridge.start())

        raw_str = getattr(getattr(event, "message_obj", None), "message_str", "") or event.message_str or ""
        first_token = (event.message_str or raw_str).strip().lstrip("/#").split(None, 1)[0].lower() if (event.message_str or raw_str).strip() else ""
        if first_token in {"phi_status", "phi_reload", "phi_install"}:
            return

        if not self.bridge.is_ready:
            if not self._looks_like_phi_command(raw_str):
                return
            if self.bridge.state == "installing":
                yield event.plain_result("Phi-Plugin 正在首次安装 Node.js 运行依赖，请稍候片刻再试~")
                event.stop_event()
                return
            if self.bridge.state in {"idle", "starting"}:
                yield event.plain_result("Phi-Plugin 正在初始化曲库与运行环境，请稍候几秒再试~")
                event.stop_event()
                return
            yield event.plain_result(
                f"Phi-Plugin 尚未就绪：{self.bridge.last_error or self.bridge.state}\n"
                "管理员可发送 /phi_status 查看诊断信息，或发送 /phi_install 安装依赖。"
            )
            event.stop_event()
            return

        try:
            result = await self.bridge.dispatch_event(event)
        except Exception as exc:
            logger.error(f"[phi-plugin] 分发消息失败: {exc}")
            return

        if result.get("handled") and result.get("block", True):
            event.stop_event()

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("phi_status")
    async def cmd_phi_status(self, event: AstrMessageEvent):
        """查看 Phi-Plugin 运行状态、渲染后端与数据目录（仅管理员）。"""
        status = await self.bridge.get_status()
        bridge_info = status.get("bridge") or {}
        renderer = bridge_info.get("renderer") or {}
        lines = [
            "=== Phi-Plugin (AstrBot) 状态 ===",
            f"运行状态: {status['state']}",
            f"插件版本: {bridge_info.get('version') or '未知'} (Phigros {bridge_info.get('phigrosVersion') or '未知'})",
            f"Node.js: {status['nodeVersion'] or '未检测到'} ({status['nodeExecutable'] or '无'})",
            f"已加载模块: {bridge_info.get('appCount', 0)} 个 App / {bridge_info.get('ruleCount', 0)} 条规则",
            f"当前命令头: {bridge_info.get('cmdhead', self.config.get('cmdhead', 'phi'))}",
            f"渲染后端配置: {status['renderBackendConfig']}",
            f"实际渲染器: {renderer.get('active', '未初始化')} ({renderer.get('source', '-')}, 并发 {renderer.get('concurrency', '-')})",
            f"Python Playwright: {'可用' if status['hasPlaywright'] else '未安装'}",
            f"Chromium 路径: {status['chromiumPath'] or '未自动探测到'}",
            f"数据目录: {status['dataDir']}",
        ]
        if status.get("missingNodePackages"):
            lines.append(f"缺少 Node 依赖: {', '.join(status['missingNodePackages'])}")
        if status.get("lastError"):
            lines.append(f"最近错误: {status['lastError']}")
        yield event.plain_result("\n".join(lines))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("phi_reload")
    async def cmd_phi_reload(self, event: AstrMessageEvent):
        """重载 Phi-Plugin 配置并重启 Node.js 运行时（仅管理员）。"""
        yield event.plain_result("正在重启 Phi-Plugin 运行时并重载配置...")
        ok = await self.bridge.start()
        if ok:
            status = await self.bridge.get_status()
            bridge_info = status.get("bridge") or {}
            yield event.plain_result(
                f"Phi-Plugin 重载成功！已加载 {bridge_info.get('appCount', 0)} 个模块，"
                f"渲染器：{(bridge_info.get('renderer') or {}).get('active', '未知')}。"
            )
        else:
            yield event.plain_result(f"Phi-Plugin 重载失败：{self.bridge.last_error}")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("phi_install")
    async def cmd_phi_install(self, event: AstrMessageEvent):
        """手动安装/修复 Phi-Plugin 所需的 Node.js 运行依赖并启动插件（仅管理员）。"""
        yield event.plain_result("正在安装 Phi-Plugin 的 Node.js 运行依赖，请稍候...")
        ok, msg = await self.bridge.install_node_dependencies()
        if not ok:
            yield event.plain_result(f"安装失败：{msg}")
            return
        started = await self.bridge.start()
        if started:
            yield event.plain_result("Node.js 依赖安装完成，Phi-Plugin 已成功启动！")
        else:
            yield event.plain_result(f"依赖安装完成，但启动失败：{self.bridge.last_error}")

    async def terminate(self) -> None:
        """Gracefully tear down the Node.js worker and browser processes on unload/reload."""
        if self._startup_task is not None and not self._startup_task.done():
            self._startup_task.cancel()
            try:
                await self._startup_task
            except (asyncio.CancelledError, Exception):
                pass
        await self.bridge.shutdown()
