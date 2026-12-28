"""Unit & end-to-end tests for the AstrBot Phi-Plugin Python bridge & Star entry."""

from __future__ import annotations

import asyncio
import base64
import importlib
import json
import logging
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from astrbot_phi.bridge import PhiRuntimeBridge, check_node_dependencies, discover_node_executable
from astrbot_phi.config_bridge import apply_node_settings_to_config, build_node_settings
from astrbot_phi.message_codec import SessionOriginStore, build_message_chain, extract_event_payload

PNG_1X1_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+X2dIAAAAASUVORK5CYII="
)


class MockPlain:
    def __init__(self, text: str):
        self.text = text


class MockAt:
    def __init__(self, qq: str):
        self.qq = qq


class MockReply:
    def __init__(self, id: str):
        self.id = id


class MockImage:
    def __init__(self, kind: str, value: str):
        self.kind = kind
        self.value = value

    @classmethod
    def fromFileSystem(cls, path: str) -> "MockImage":
        assert Path(path).is_file(), f"Image path does not exist: {path}"
        return cls("file", path)

    @classmethod
    def fromURL(cls, url: str) -> "MockImage":
        return cls("url", url)

    @classmethod
    def fromBase64(cls, b64: str) -> "MockImage":
        return cls("base64", b64)


class MockFile:
    def __init__(self, file: str = "", name: str = ""):
        self.file = file
        self.name = name


class MockCompMod:
    Plain = MockPlain
    At = MockAt
    Reply = MockReply
    Image = MockImage
    File = MockFile


class MockMessageChain:
    def __init__(self, chain: list[Any] | None = None):
        self.chain = list(chain or [])


class MockAstrBotConfig(dict):
    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.save_calls = 0

    def save_config(self) -> None:
        self.save_calls += 1


class MockMessageObj:
    def __init__(self, message_str: str, message_id: str = "msg-1", message: list[Any] | None = None, role: str = "member"):
        self.message_str = message_str
        self.message_id = message_id
        self.message = list(message or [MockPlain(message_str)])
        self.raw_message = {"sender": {"role": role}}


class MockEvent:
    def __init__(
        self,
        *,
        raw_msg: str,
        stripped_msg: str | None = None,
        user_id: str = "10001",
        sender_name: str = "Tester",
        group_id: str = "20002",
        is_private: bool = False,
        is_admin: bool = False,
        is_wake: bool = False,
        platform: str = "aiocqhttp",
        role: str = "member",
    ):
        self.message_str = raw_msg if stripped_msg is None else stripped_msg
        self.message_obj = MockMessageObj(raw_msg, role=role)
        self._user_id = user_id
        self._sender_name = sender_name
        self._group_id = "" if is_private else group_id
        self._is_private = is_private
        self._is_admin = is_admin
        self.is_wake = is_wake
        self._platform = platform
        self.unified_msg_origin = (
            f"{platform}:FriendMessage:{user_id}" if is_private else f"{platform}:GroupMessage:{group_id}"
        )
        self.sent_chains: list[MockMessageChain] = []
        self.stopped = False

    def get_sender_id(self) -> str:
        return self._user_id

    def get_sender_name(self) -> str:
        return self._sender_name

    def get_group_id(self) -> str:
        return self._group_id

    def get_self_id(self) -> str:
        return "99999"

    def get_platform_name(self) -> str:
        return self._platform

    def get_platform_id(self) -> str:
        return self._platform

    def is_private_chat(self) -> bool:
        return self._is_private

    def is_admin(self) -> bool:
        return self._is_admin

    def get_messages(self) -> list[Any]:
        return self.message_obj.message

    def stop_event(self) -> None:
        self.stopped = True

    def plain_result(self, text: str) -> MockMessageChain:
        return MockMessageChain([MockPlain(text)])

    async def send(self, chain: MockMessageChain) -> dict[str, Any]:
        self.sent_chains.append(chain)
        return {"message_id": f"sent-{len(self.sent_chains)}"}


class MockContext:
    def __init__(self) -> None:
        self.proactive_sends: list[tuple[str, MockMessageChain]] = []

    async def send_message(self, umo: str, chain: MockMessageChain) -> bool:
        self.proactive_sends.append((umo, chain))
        return True


class TestAstrBotConfigAndCodec(unittest.TestCase):
    def test_schema_and_metadata_valid(self) -> None:
        schema = json.loads((REPO_ROOT / "_conf_schema.json").read_text(encoding="utf-8"))
        self.assertIn("cmdhead", schema)
        self.assertIn("render_backend", schema)
        self.assertIn("render_settings", schema)
        self.assertIn("system_settings", schema)
        self.assertIn("game_settings", schema)
        self.assertIn("api_credentials", schema)
        self.assertEqual(schema["render_settings"]["type"], "object")
        self.assertIn("items", schema["render_settings"])

        meta_text = (REPO_ROOT / "metadata.yaml").read_text(encoding="utf-8")
        self.assertIn("name: astrbot_plugin_phi", meta_text)
        self.assertIn("repo: https://github.com/Miraculy/astrbot_plugin_phi", meta_text)

    def test_bidirectional_config_mapping(self) -> None:
        cfg = MockAstrBotConfig(
            {
                "cmdhead": "pgr",
                "render_backend": "playwright",
                "render_settings": {"renderScale": 120, "renderNum": 2},
                "system_settings": {"onLinePhiIllUrl": "3", "githubProxy": "false", "openPhiPluginApi": False},
                "game_settings": {"GuessTipDefaultLevel": "-1", "GrksTolerance": 0.15},
            }
        )
        settings, runtime = build_node_settings(cfg)
        self.assertEqual(settings["cmdhead"], "pgr")
        self.assertEqual(settings["renderer"], "auto")
        self.assertEqual(runtime["renderBackend"], "playwright")
        self.assertEqual(settings["onLinePhiIllUrl"], 3)
        self.assertIs(settings["githubProxy"], False)
        self.assertEqual(settings["GuessTipDefaultLevel"], -1)
        self.assertAlmostEqual(settings["GrksTolerance"], 0.15)

        changed = apply_node_settings_to_config(
            cfg,
            {"cmdhead": "phi", "renderScale": 150, "onLinePhiIllUrl": 2, "apiBotClientId": "bot-123"},
        )
        self.assertTrue(changed)
        self.assertEqual(cfg.save_calls, 1)
        self.assertEqual(cfg["cmdhead"], "phi")
        self.assertEqual(cfg["render_settings"]["renderScale"], 150)
        self.assertEqual(cfg["system_settings"]["onLinePhiIllUrl"], "2")
        self.assertEqual(cfg["api_credentials"]["apiBotClientId"], "bot-123")

    def test_event_extraction_and_message_chain(self) -> None:
        ev = MockEvent(raw_msg="/phi b30", stripped_msg="phi b30", is_wake=True, role="admin")
        ev.message_obj.message = [MockAt("99999"), MockPlain("/phi b30 "), MockAt("55555")]
        payload = extract_event_payload(ev, "ev-1")
        self.assertEqual(payload["rawMsg"], "/phi b30")
        self.assertEqual(payload["strippedMsg"], "phi b30")
        self.assertEqual(payload["atTargets"], ["55555"])
        self.assertTrue(payload["isAdmin"])
        self.assertFalse(payload["isMaster"])

        with tempfile.TemporaryDirectory() as tmp:
            img_path = Path(tmp) / "test.png"
            img_path.write_bytes(base64.b64decode(PNG_1X1_B64))
            chain, temps = build_message_chain(
                [
                    {"type": "at", "userId": "10001"},
                    {"type": "text", "text": "hello "},
                    {"type": "text", "text": "world"},
                    {"type": "image", "path": str(img_path), "temp": True},
                ],
                quote_message_id="msg-1",
                comp_mod=MockCompMod,
                message_chain_cls=MockMessageChain,
            )
            self.assertEqual(len(chain.chain), 4)
            self.assertIsInstance(chain.chain[0], MockReply)
            self.assertIsInstance(chain.chain[1], MockAt)
            self.assertEqual(chain.chain[2].text, "hello world")
            self.assertIsInstance(chain.chain[3], MockImage)
            self.assertEqual(temps, [str(img_path)])

            # qq_official must NOT emit Comp.At (which becomes raw `<qqbot-at-user ... />`)
            qq_chain, _ = build_message_chain(
                [
                    {"type": "at", "userId": "2D87E8B9407E41FE235F1042C3079BA4"},
                    {"type": "text", "text": " 绑定成功"},
                    {"type": "image", "path": str(img_path), "temp": False},
                ],
                platform="qq_official",
                sender_id="2D87E8B9407E41FE235F1042C3079BA4",
                comp_mod=MockCompMod,
                message_chain_cls=MockMessageChain,
            )
            self.assertEqual(len(qq_chain.chain), 2)
            self.assertIsInstance(qq_chain.chain[0], MockPlain)
            self.assertEqual(qq_chain.chain[0].text, "绑定成功")
            self.assertIsInstance(qq_chain.chain[1], MockImage)

    def test_session_origin_store(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionOriginStore(Path(tmp) / "origins.json")
            store.record(
                {
                    "unifiedMsgOrigin": "aiocqhttp:GroupMessage:20002",
                    "platform": "aiocqhttp",
                    "platformId": "aiocqhttp",
                    "userId": "10001",
                    "groupId": "20002",
                    "isPrivate": False,
                }
            )
            self.assertEqual(
                store.resolve_target({"scene": "group", "platform": "aiocqhttp", "chatId": "20002"}),
                "aiocqhttp:GroupMessage:20002",
            )
            self.assertEqual(
                store.resolve_private("10001", "aiocqhttp"),
                "aiocqhttp:FriendMessage:10001",
            )


class TestAstrBotEndToEndBridge(unittest.IsolatedAsyncioTestCase):
    async def test_live_python_node_bridge_commands_render_and_reload(self) -> None:
        node_bin = discover_node_executable()
        self.assertTrue(node_bin, "Node.js must be installed to run end-to-end test")
        missing = check_node_dependencies(REPO_ROOT)
        if missing:
            self.skipTest(f"Node dependencies not installed yet: {missing}")

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "astrbot_phi_data"
            ctx = MockContext()
            cfg = MockAstrBotConfig(
                {
                    "cmdhead": "phi",
                    "render_backend": "playwright",
                    "auto_install_node_deps": False,
                    "system_settings": {"openPhiPluginApi": False},
                }
            )
            bridge = PhiRuntimeBridge(
                plugin_root=REPO_ROOT,
                data_dir=data_dir,
                context=ctx,
                config=cfg,
                logger=logging.getLogger("test_astrbot_phi"),
                comp_mod=MockCompMod,
                message_chain_cls=MockMessageChain,
            )

            rendered_html_files: list[dict[str, Any]] = []

            async def fake_render(params: dict[str, Any]) -> dict[str, Any]:
                html_path = Path(params["htmlFile"])
                content = html_path.read_text(encoding="utf-8")
                rendered_html_files.append({"name": params["name"], "len": len(content), "has_html": "<html" in content.lower()})
                out_img = data_dir / "temp" / f"mock_{len(rendered_html_files)}.png"
                out_img.parent.mkdir(parents=True, exist_ok=True)
                out_img.write_bytes(base64.b64decode(PNG_1X1_B64))
                return {"images": [{"path": str(out_img), "temp": True}]}

            bridge.renderer.render = fake_render  # type: ignore[method-assign]

            try:
                started = await bridge.start()
                self.assertTrue(started, f"Bridge failed to start: {bridge.last_error}")
                self.assertTrue(bridge.is_ready)

                status = await bridge.get_status()
                self.assertGreaterEqual(status["bridge"]["appCount"], 15)
                self.assertEqual(status["bridge"]["renderer"]["active"], "astrbot")

                # 1. Ordinary group message should NOT be handled
                ev_chat = MockEvent(raw_msg="今天天气真不错", stripped_msg="今天天气真不错")
                res_chat = await bridge.dispatch_event(ev_chat)
                self.assertFalse(res_chat["handled"])
                self.assertEqual(len(ev_chat.sent_chains), 0)

                # 2. Text command `/phi tkhelp` (with AstrBot wake_prefix stripped)
                ev_tk = MockEvent(raw_msg="/phi tkhelp", stripped_msg="phi tkhelp", is_wake=True)
                res_tk = await bridge.dispatch_event(ev_tk)
                self.assertTrue(res_tk["handled"])
                self.assertTrue(res_tk["block"])
                self.assertGreaterEqual(len(ev_tk.sent_chains), 1)
                plain_reply = "".join(
                    c.text for chain in ev_tk.sent_chains for c in chain.chain if isinstance(c, MockPlain)
                )
                self.assertIn("sessionToken", plain_reply)

                # 3. Rendered image command `#phi help`
                ev_help = MockEvent(raw_msg="#phi help", stripped_msg="#phi help")
                res_help = await bridge.dispatch_event(ev_help)
                self.assertTrue(res_help["handled"])
                self.assertGreaterEqual(len(rendered_html_files), 1)
                self.assertTrue(rendered_html_files[0]["has_html"])
                image_comps = [
                    c for chain in ev_help.sent_chains for c in chain.chain if isinstance(c, MockImage)
                ]
                self.assertGreaterEqual(len(image_comps), 1)

                # 4. Song lookup `/phi song Igallta` (triggers atlas HTML render)
                before_renders = len(rendered_html_files)
                ev_song = MockEvent(raw_msg="/phi song Igallta", stripped_msg="phi song Igallta", is_wake=True)
                res_song = await bridge.dispatch_event(ev_song)
                self.assertTrue(res_song["handled"])
                self.assertGreater(len(rendered_html_files), before_renders)

                # 5. Interactive guess letter game lifecycle (#phi ltr -> /开 a -> #phi ans -> normal chat ignored)
                ev_ltr = MockEvent(raw_msg="#phi ltr", stripped_msg="#phi ltr", group_id="30003")
                res_ltr = await bridge.dispatch_event(ev_ltr)
                self.assertTrue(res_ltr["handled"])
                self.assertGreaterEqual(len(ev_ltr.sent_chains), 1)

                ev_open = MockEvent(raw_msg="/开 a", stripped_msg="开 a", group_id="30003", is_wake=True)
                res_open = await bridge.dispatch_event(ev_open)
                self.assertTrue(res_open["handled"])

                ev_ans = MockEvent(raw_msg="#phi ans", stripped_msg="#phi ans", group_id="30003")
                res_ans = await bridge.dispatch_event(ev_ans)
                self.assertTrue(res_ans["handled"])

                ev_after = MockEvent(raw_msg="随便聊一句", stripped_msg="随便聊一句", group_id="30003")
                res_after = await bridge.dispatch_event(ev_after)
                self.assertFalse(res_after["handled"])

                # 6. Private chat plain prefix (`phi tkhelp` without / or #)
                ev_priv = MockEvent(raw_msg="phi tkhelp", stripped_msg="phi tkhelp", is_private=True)
                res_priv = await bridge.dispatch_event(ev_priv)
                self.assertTrue(res_priv["handled"])

                # 7. Hot-reload `cmdhead` from `phi` -> `pgr`
                cfg["cmdhead"] = "pgr"
                reload_res = await bridge.reload_config()
                self.assertTrue(reload_res.get("ok"))
                ev_pgr = MockEvent(raw_msg="/pgr tkhelp", stripped_msg="pgr tkhelp", is_wake=True)
                res_pgr = await bridge.dispatch_event(ev_pgr)
                self.assertTrue(res_pgr["handled"])
            finally:
                await bridge.shutdown()

            # Ensure plugin persisted config/data strictly inside StarTools data_dir
            self.assertTrue((data_dir / "config" / "config.yaml").is_file())


class TestMainStarEntryImport(unittest.IsolatedAsyncioTestCase):
    async def test_main_star_loads_with_astrbot_api_contract(self) -> None:
        """Verify main.py conforms to AstrBot Star API without requiring full AstrBot install."""
        with tempfile.TemporaryDirectory() as tmp:
            fake_data_dir = Path(tmp) / "star_data"

            # Build minimal mock astrbot.api namespace matching AstrBot v4 contract
            astrbot_mod = types.ModuleType("astrbot")
            api_mod = types.ModuleType("astrbot.api")
            event_mod = types.ModuleType("astrbot.api.event")
            star_mod = types.ModuleType("astrbot.api.star")
            comp_mod = types.ModuleType("astrbot.api.message_components")

            class _Filter:
                class EventMessageType:
                    ALL = "ALL"

                class PermissionType:
                    ADMIN = "ADMIN"

                @staticmethod
                def event_message_type(*args: Any, **kwargs: Any):
                    return lambda fn: fn

                @staticmethod
                def permission_type(*args: Any, **kwargs: Any):
                    return lambda fn: fn

                @staticmethod
                def command(*args: Any, **kwargs: Any):
                    return lambda fn: fn

            class _Star:
                def __init__(self, context: Any):
                    self.context = context

            class _StarTools:
                @staticmethod
                def get_data_dir() -> Path:
                    return fake_data_dir

            api_mod.AstrBotConfig = MockAstrBotConfig  # type: ignore[attr-defined]
            api_mod.logger = logging.getLogger("mock_astrbot")  # type: ignore[attr-defined]
            event_mod.AstrMessageEvent = MockEvent  # type: ignore[attr-defined]
            event_mod.MessageChain = MockMessageChain  # type: ignore[attr-defined]
            event_mod.filter = _Filter  # type: ignore[attr-defined]
            star_mod.Context = MockContext  # type: ignore[attr-defined]
            star_mod.Star = _Star  # type: ignore[attr-defined]
            star_mod.StarTools = _StarTools  # type: ignore[attr-defined]
            comp_mod.Plain = MockPlain  # type: ignore[attr-defined]
            comp_mod.At = MockAt  # type: ignore[attr-defined]
            comp_mod.Reply = MockReply  # type: ignore[attr-defined]
            comp_mod.Image = MockImage  # type: ignore[attr-defined]
            comp_mod.File = MockFile  # type: ignore[attr-defined]

            injected = {
                "astrbot": astrbot_mod,
                "astrbot.api": api_mod,
                "astrbot.api.event": event_mod,
                "astrbot.api.star": star_mod,
                "astrbot.api.message_components": comp_mod,
            }
            old_modules = {k: sys.modules.get(k) for k in injected}
            sys.modules.update(injected)
            try:
                # Simulate AstrBot importing the plugin package (`<plugin_dir>.main`)
                pkg_name = "_test_phi_plugin_pkg"
                pkg = types.ModuleType(pkg_name)
                pkg.__path__ = [str(REPO_ROOT)]
                sys.modules[pkg_name] = pkg
                spec = importlib.util.spec_from_file_location(f"{pkg_name}.main", REPO_ROOT / "main.py")
                assert spec and spec.loader
                mod = importlib.util.module_from_spec(spec)
                sys.modules[f"{pkg_name}.main"] = mod
                spec.loader.exec_module(mod)

                plugin = mod.PhiPlugin(
                    MockContext(),
                    MockAstrBotConfig({"cmdhead": "phi", "auto_install_node_deps": False}),
                )
                self.assertEqual(plugin.data_dir, fake_data_dir)
                # /phi_status should work even before bridge starts
                ev = MockEvent(raw_msg="/phi_status", stripped_msg="phi_status", is_admin=True)
                outputs = [item async for item in plugin.cmd_phi_status(ev)]
                self.assertEqual(len(outputs), 1)
                self.assertIn("Phi-Plugin (AstrBot)", outputs[0].chain[0].text)
                await plugin.terminate()
            finally:
                for k, v in old_modules.items():
                    if v is None:
                        sys.modules.pop(k, None)
                    else:
                        sys.modules[k] = v
                for k in list(sys.modules):
                    if k.startswith("_test_phi_plugin_pkg"):
                        sys.modules.pop(k, None)


if __name__ == "__main__":
    unittest.main()
