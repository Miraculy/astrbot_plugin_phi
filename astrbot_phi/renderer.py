"""Host HTML screenshot renderer for AstrBot (Python Playwright + AstrBot t2i fallback)."""

from __future__ import annotations

import asyncio
import importlib.util
import os
import shutil
import uuid
from pathlib import Path
from typing import Any, Callable, Coroutine


def has_python_playwright() -> bool:
    """Return True if the `playwright` Python package is importable."""
    return importlib.util.find_spec("playwright") is not None


def discover_chromium(configured_path: str = "") -> str:
    """Auto-detect an available Chromium/Chrome/Edge executable on the host."""
    if configured_path:
        expanded = os.path.expanduser(configured_path)
        if os.path.isfile(expanded):
            return expanded

    # 1. Check Playwright's installed browser cache
    cache_roots: list[Path] = []
    env_browsers = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if env_browsers and env_browsers != "0":
        cache_roots.append(Path(os.path.expanduser(env_browsers)))
    cache_roots.extend(
        [
            Path.home() / ".cache" / "ms-playwright",
            Path.home() / "Library" / "Caches" / "ms-playwright",
            Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"
            if os.environ.get("LOCALAPPDATA")
            else Path("/nonexistent"),
        ]
    )
    playwright_relatives = [
        "chrome-linux/chrome",
        "chrome-linux64/chrome",
        "chrome-headless-shell-linux64/chrome-headless-shell",
        "chrome-mac/Chromium.app/Contents/MacOS/Chromium",
        "chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
        "chrome-win/chrome.exe",
        "chrome-win64/chrome.exe",
    ]
    for root in cache_roots:
        if not root.is_dir():
            continue
        for entry in sorted(root.glob("chromium*"), reverse=True):
            for rel in playwright_relatives:
                candidate = entry / rel
                if candidate.is_file():
                    return str(candidate)

    # 2. Check standard system binaries
    for binary in (
        "chromium",
        "chromium-browser",
        "google-chrome",
        "google-chrome-stable",
        "microsoft-edge",
        "msedge",
    ):
        found = shutil.which(binary)
        if found:
            return found

    static_candidates = [
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    for path_str in static_candidates:
        if os.path.isfile(path_str):
            return path_str
    return ""


class AstrBotHtmlRenderer:
    """Renders compiled local HTML files into screenshots using Playwright or AstrBot fallback."""

    def __init__(
        self,
        temp_dir: Path,
        *,
        chromium_path: str = "",
        idle_timeout_seconds: float = 1800.0,
        restart_every: int = 100,
        astrbot_html_render: Callable[..., Coroutine[Any, Any, str]] | None = None,
        logger: Any = None,
    ):
        self.temp_dir = temp_dir
        self.output_dir = temp_dir / "rendered"
        self.chromium_path = chromium_path
        self.idle_timeout_seconds = idle_timeout_seconds
        self.restart_every = restart_every
        self.astrbot_html_render = astrbot_html_render
        self.logger = logger

        self._lock = asyncio.Lock()
        self._playwright: Any = None
        self._browser: Any = None
        self._render_count = 0
        self._idle_handle: asyncio.TimerHandle | None = None
        self._closed = False

    def update_chromium_path(self, chromium_path: str) -> None:
        self.chromium_path = chromium_path

    def _cancel_idle_timer(self) -> None:
        if self._idle_handle is not None:
            self._idle_handle.cancel()
            self._idle_handle = None

    def _schedule_idle_close(self) -> None:
        self._cancel_idle_timer()
        if self._closed or self._browser is None or self.idle_timeout_seconds <= 0:
            return
        loop = asyncio.get_running_loop()
        self._idle_handle = loop.call_later(
            self.idle_timeout_seconds,
            lambda: asyncio.create_task(self.close_browser()),
        )

    async def _ensure_browser(self) -> Any:
        if self._browser is not None and self._browser.is_connected():
            return self._browser
        await self._close_browser_unlocked()

        from playwright.async_api import async_playwright  # type: ignore[import-not-found]

        self._playwright = await async_playwright().start()
        launch_kwargs: dict[str, Any] = {
            "headless": True,
            "args": [
                "--disable-gpu",
                "--disable-setuid-sandbox",
                "--no-sandbox",
                "--no-zygote",
            ],
        }
        detected = discover_chromium(self.chromium_path)
        if detected:
            launch_kwargs["executable_path"] = detected

        try:
            self._browser = await self._playwright.chromium.launch(**launch_kwargs)
        except Exception:
            if "executable_path" in launch_kwargs:
                launch_kwargs.pop("executable_path", None)
                self._browser = await self._playwright.chromium.launch(**launch_kwargs)
            else:
                raise
        return self._browser

    async def _close_browser_unlocked(self) -> None:
        self._cancel_idle_timer()
        browser, self._browser = self._browser, None
        pw, self._playwright = self._playwright, None
        if browser is not None:
            try:
                await browser.close()
            except Exception:
                pass
        if pw is not None:
            try:
                await pw.stop()
            except Exception:
                pass

    async def close_browser(self) -> None:
        async with self._lock:
            await self._close_browser_unlocked()

    async def shutdown(self) -> None:
        self._closed = True
        await self.close_browser()

    async def render(self, params: dict[str, Any]) -> dict[str, Any]:
        """Screenshot a compiled HTML file and return `{'images': [{'path': ..., 'temp': True}]}`."""
        html_file = str(params.get("htmlFile") or "")
        if not html_file or not os.path.isfile(html_file):
            raise FileNotFoundError(f"HTML 模板输出文件不存在: {html_file}")

        if has_python_playwright():
            return await self._render_with_playwright(html_file, params)

        if self.astrbot_html_render is not None:
            return await self._render_with_astrbot_t2i(html_file, params)

        raise RuntimeError(
            "未检测到可用的浏览器渲染引擎。请执行以下任一方案后重启插件：\n"
            "1. 安装 Python Playwright：`pip install playwright && playwright install chromium`\n"
            "2. 或在插件目录安装 Node Puppeteer：`npm install puppeteer`（并安装系统 Chromium/Chrome）"
        )

    async def _render_with_playwright(self, html_file: str, params: dict[str, Any]) -> dict[str, Any]:
        img_type = str(params.get("imgType") or "jpeg").lower()
        if img_type not in {"jpeg", "png"}:
            img_type = "jpeg"
        ext = "jpg" if img_type == "jpeg" else "png"
        quality = int(params.get("quality") or 90)
        quality = max(1, min(100, quality))
        omit_background = bool(params.get("omitBackground") and img_type != "jpeg")
        multi_page = bool(params.get("multiPage"))
        page_height = max(1, int(params.get("multiPageHeight") or 4000))
        timeout_ms = max(1000, int(params.get("timeout") or 30000))

        self.output_dir.mkdir(parents=True, exist_ok=True)
        file_url = Path(html_file).resolve().as_uri()

        async with self._lock:
            self._cancel_idle_timer()
            browser = await self._ensure_browser()
            page = await browser.new_page(viewport={"width": 800, "height": 600})
            try:
                await page.goto(file_url, wait_until="networkidle", timeout=timeout_ms)
                await page.evaluate(
                    """async () => {
                        if (document.fonts && document.fonts.ready) {
                            await document.fonts.ready;
                        }
                        if (typeof window.adjustFontSize === 'function') {
                            window.adjustFontSize();
                        }
                    }"""
                )

                body = await page.query_selector("#container") or await page.query_selector("body")
                if body is None:
                    raise RuntimeError("未找到可截图的页面节点")
                box = await body.bounding_box()
                if not box or box["width"] <= 0 or box["height"] <= 0:
                    raise RuntimeError("页面尺寸为空，无法截图")

                shot_opts: dict[str, Any] = {
                    "type": "jpeg" if multi_page else img_type,
                    "omit_background": omit_background,
                }
                if shot_opts["type"] == "jpeg":
                    shot_opts["quality"] = quality

                images: list[dict[str, Any]] = []
                if not multi_page:
                    out_path = self.output_dir / f"{uuid.uuid4().hex}.{ext}"
                    await body.screenshot(path=str(out_path), **shot_opts)
                    images.append({"path": str(out_path), "temp": True})
                    self._render_count += 1
                else:
                    total_height = int(-(-box["height"] // 1))
                    viewport_width = max(1, int(-(-box["width"] // 1)))
                    num_pages = max(1, (total_height + page_height - 1) // page_height)
                    for idx in range(num_pages):
                        remain = total_height - page_height * idx
                        cur_height = max(1, min(page_height, remain))
                        if num_pages > 1:
                            await page.set_viewport_size(
                                {
                                    "width": viewport_width,
                                    "height": cur_height + (0 if idx == num_pages - 1 else 100),
                                }
                            )
                            await page.evaluate(f"window.scrollTo(0, {page_height * idx})")
                        out_path = self.output_dir / f"{uuid.uuid4().hex}_{idx}.jpg"
                        if num_pages == 1:
                            await body.screenshot(path=str(out_path), **shot_opts)
                        else:
                            await page.screenshot(path=str(out_path), **shot_opts)
                        images.append({"path": str(out_path), "temp": True})
                        self._render_count += 1

                if self.restart_every > 0 and self._render_count % self.restart_every == 0:
                    await self._close_browser_unlocked()
                else:
                    self._schedule_idle_close()
                return {"images": images}
            finally:
                try:
                    await page.close()
                except Exception:
                    pass

    async def _render_with_astrbot_t2i(self, html_file: str, params: dict[str, Any]) -> dict[str, Any]:
        """Fallback to AstrBot's built-in Star.html_render when no local browser is available."""
        html_content = Path(html_file).read_text(encoding="utf-8")
        # Escape Jinja2 delimiters since art-template already rendered the final HTML.
        safe_tmpl = "{% raw %}" + html_content.replace("{% endraw %}", "{% endraw %}{{ '{% endraw %}' }}{% raw %}") + "{% endraw %}"
        options: dict[str, Any] = {
            "type": str(params.get("imgType") or "jpeg"),
            "full_page": True,
        }
        if options["type"] == "jpeg":
            options["quality"] = int(params.get("quality") or 90)
        assert self.astrbot_html_render is not None
        result_path = await self.astrbot_html_render(safe_tmpl, {}, return_url=False, options=options)
        if not result_path or not os.path.isfile(result_path):
            raise RuntimeError(f"AstrBot html_render 返回无效路径: {result_path}")
        return {"images": [{"path": str(result_path), "temp": False}]}
