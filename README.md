<div align="center">

# astrbot_plugin_phi

[![AstrBot](https://img.shields.io/badge/AstrBot-Plugin-7c3aed?style=flat-square)](https://docs.astrbot.app/dev/star/plugin-new.html)
[![Node.js](https://img.shields.io/badge/Node.js-%E2%89%A518-339933?style=flat-square&logo=node.js&logoColor=white)](https://nodejs.org/)
![version](https://img.shields.io/badge/插件版本-1.0.3-9cf?style=flat-square)
![version](https://img.shields.io/badge/Phigros-4.2.0-9cf?style=flat-square)
![version](https://img.shields.io/badge/PhigrosVer-163-9cf?style=flat-square)

**Phigros 查分与娱乐插件 · [AstrBot](https://github.com/AstrBotDevs/AstrBot) 适配版**

基于上游项目 [**Catrong/phi-plugin**](https://github.com/Catrong/phi-plugin) 重构适配 AstrBot，完整功能与指令详情请参考原项目仓库或安装后发送 `/phi help` 查看。

</div>

---

## 环境要求

- **AstrBot**
- **Node.js ≥ 18**（Docker 环境需确保容器内已安装 `node` / `npm`）
- **本地图片渲染器（任选其一，否则仅回退 AstrBot `html_render` 且无法加载本地字体/曲绘）**：
  - **推荐（轻量免浏览器）**：在插件目录安装 `@pixel.js/shotium`（`npm install @pixel.js/shotium`）
  - **Python Playwright**：在 AstrBot Python 环境安装 `pip install playwright && playwright install chromium`
  - **Node Puppeteer**：在插件目录安装 `npm install puppeteer` 并配置本地 Chromium/Chrome

---

## 启动流程

### 1. 安装插件

- **WebUI 安装**：AstrBot 管理面板 → **插件管理** → **安装插件** → 填入：
  ```text
  https://github.com/Miraculy/astrbot_plugin_phi
  ```
- **手动安装**：
  ```bash
  cd <AstrBot根目录>/data/plugins
  git clone --depth=1 https://github.com/Miraculy/astrbot_plugin_phi.git
  ```

### 2. 首次启动与依赖安装

1. 启用插件后，AstrBot 会自动拉起后台 Node.js 桥接进程。
2. 首次启动若缺少 `node_modules`，插件会自动在后台安装 Node.js 生产依赖（国内环境建议先在 WebUI 插件配置中将 `npm_registry` 设为 `https://registry.npmmirror.com`）。
3. 管理员发送 **`/phi_status`** 检查运行状态：
   - 确认 `运行状态: ready`
   - 确认 `实际渲染器` 已就绪（如使用 Playwright/Chromium 或 Shotium）

### 3. 下载本地曲绘（推荐）

管理员在聊天中发送以下指令下载高清曲绘（首次下载体积较大，请耐心等待）：

```text
/phi downill
```

### 4. 开始使用

- 发送 `/phi help`（或 `#phi help`）查看完整功能菜单
- 发送 `/phi bind qrcode` 或 `/phi bind <sessionToken>` 绑定 Phigros 存档
- 发送 `/phi b30` / `/phi info` 开始查分

---

## AstrBot 专属管理指令

| 指令 | 权限 | 说明 |
| --- | --- | --- |
| `/phi_status` | 管理员 | 查看插件状态、Node 版本、渲染器、Chromium 路径与数据目录 |
| `/phi_reload` | 管理员 | 重载配置并重启 Node.js 桥接进程 |
| `/phi_install` | 管理员 | 手动安装/修复 Node.js 运行依赖并启动插件 |

---

## 常用 WebUI 配置

在 AstrBot 插件配置页中可按需调整：

- `cmdhead`：命令头（默认 `phi`，不包含 `/` 或 `#`）
- `render_backend`：渲染后端（`auto` / `playwright` / `puppeteer` / `shotium`）
- `npm_registry`：npm 镜像源（如 `https://registry.npmmirror.com`）
- `chromium_path` / `node_executable`：自定义浏览器或 Node.js 路径（留空自动探测）
- `system_settings.openPhiPluginApi` / `enableOnlineScoreApi`：若联查 API 频繁超时，可关闭后改走本地直连查分

> 所有用户存档、配置、Redis 缓存与下载的曲绘统一保存在 AstrBot 分配的插件数据目录（`StarTools.get_data_dir()`），更新或重装插件不会丢失数据。

---

## 致谢与声明

- 核心功能、模板与曲库数据均来自原项目 [**Catrong/phi-plugin**](https://github.com/Catrong/phi-plugin)，遵循 [`LICENSE`](./LICENSE) 协议。
- 本插件为非官方开源工具，与 Phigros 官方无任何关联，仅供学习与交流使用。
