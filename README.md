<div align="center">

# Phi-Plugin for AstrBot (`astrbot_plugin_phi`)

[![AstrBot](https://img.shields.io/badge/AstrBot-Plugin-7c3aed?style=flat-square)](https://docs.astrbot.app/dev/star/plugin-new.html)
[![Node.js](https://img.shields.io/badge/Node.js-%E2%89%A518-339933?style=flat-square&logo=node.js&logoColor=white)](https://nodejs.org/)
![version](https://img.shields.io/badge/插件版本-1.0.3-9cf?style=flat-square)
![version](https://img.shields.io/badge/Phigros-4.2.0-9cf?style=flat-square)
![version](https://img.shields.io/badge/PhigrosVer-163-9cf?style=flat-square)
[![Upstream](https://img.shields.io/badge/Upstream-Catrong%2Fphi--plugin-blue?style=flat-square&logo=github)](https://github.com/Catrong/phi-plugin)

**适用于 [AstrBot](https://github.com/AstrBotDevs/AstrBot) 的 Phigros 全功能查分、曲库查询与猜歌娱乐插件**

基于 [`Catrong/phi-plugin`](https://github.com/Catrong/phi-plugin) 重构适配 AstrBot 平台

</div>

---

## 简介

`phi-plugin-astr`（插件 ID：`astrbot_plugin_phi`）将完整的 `phi-plugin` 核心业务能力移植到了 **AstrBot**。

- **完整功能保留**：支持 TapTap 扫码 / `sessionToken` 绑定、B30/B19/P30/X30/FC30、单曲成绩、推分建议、谱面标签分析、历史成绩统计、章节/定数表/理论分表、曲目图鉴与检索、主题市场，以及猜曲绘、开字母、提示猜歌、弗一把、猜 RKS（单机/匹配）等全部小游戏。
- **原生 AstrBot 规范**：根目录提供标准 `metadata.yaml`、`_conf_schema.json`、`main.py`（`Star` 子类）与 `requirements.txt`，支持 WebUI 可视化配置与插件市场/仓库链接直接安装。
- **数据隔离持久化**：所有用户存档、YAML 配置、持久化 Redis 缓存、曲绘资源与备份文件均保存在 AstrBot 分配的插件数据目录（`StarTools.get_data_dir()`），插件更新或重装不会覆盖用户数据。
- **多渲染后端支持**：自动适配 Python `playwright`、Node `puppeteer`、`@pixel.js/shotium` 以及 AstrBot 内置 `html_render` 兜底。

---

## 运行原理与架构

为完整保留 `phi-plugin` 全部业务逻辑与 46 套 `art-template` 渲染模板，同时严格遵循 AstrBot 的 Python `Star` 插件模型，本插件采用 **Python Star + Node.js JSON-RPC 2.0 桥接** 架构：

```text
AstrBot (Python)
 └─ main.py (PhiPlugin: Star)
     └─ astrbot_phi/
         ├─ bridge.py         # Node.js 子进程生命周期、自动安装依赖、双向 NDJSON JSON-RPC 2.0
         ├─ config_bridge.py  # WebUI _conf_schema.json ↔ phi-plugin 配置双向同步
         ├─ message_codec.py  # AstrMessageEvent / MessageChain 编解码与主动会话 UMO 记忆
         └─ renderer.py       # Python Playwright 本地 HTML 截图与 AstrBot html_render 兜底
              ⇅  stdio NDJSON JSON-RPC 2.0
Node.js Sidecar
 └─ astrbot_bridge.js
     ├─ components/platform/astrbot.js       # PlatformAdapter 实现、消息分发、多轮上下文、后台任务
     ├─ components/platform/astrbotRedis.js  # 基于数据目录原子落盘的持久化 Redis/ZSet
     ├─ model/render/astrbotRenderer.js      # 模板编译与宿主截图桥接
     └─ apps/ · lib/ · model/ · resources/   # phi-plugin 核心业务、存档解密与渲染模板
```

> 说明：本仓库仍保留了原 `phi-plugin` 的 `index.js` / `koishi.js` 入口与核心代码结构，便于后续跟进上游曲库与功能更新。

---

## 环境要求

1. **AstrBot**（支持标准 `Star` 与 `StarTools.get_data_dir()` 的现代版本）。
2. **Node.js ≥ 18**（建议 Node.js 20 / 22+；若选择 Node `puppeteer@^26.3.0`，需 Node.js ≥ 22.12.0）。
   - 如果 AstrBot 运行在 Docker 容器中且镜像内未预装 Node.js，需要在容器或自定义镜像中安装 `nodejs` 与 `npm`（或配置宿主机挂载的 Node 路径到 `node_executable`）。
3. **浏览器截图引擎（任选其一，用于生成 B30 / 图鉴 / 帮助等图片）**：
   - **方案 A（推荐）：Python Playwright**
     ```bash
     pip install playwright
     playwright install chromium
     ```
     （若宿主机已安装系统 Chrome / Chromium / Edge，可只安装 `pip install playwright`，插件会自动探测系统浏览器路径，或在 WebUI `chromium_path` 手动填写。）
   - **方案 B：Node Puppeteer**
     在插件目录执行 `npm install puppeteer`（并确保有可用 Chromium/Chrome）。
   - **方案 C：Node Shotium**
     在插件目录执行 `npm install @pixel.js/shotium`（无需额外安装 Chromium，需平台支持原生二进制包）。
   - **方案 D：AstrBot 内置 `html_render` 兜底**
     当未安装本地浏览器引擎时尝试回落至 AstrBot 的 `html_render`；但由于 `phi-plugin` 模板引用了大量本地字体与曲绘路径，复杂卡片仍强烈建议使用方案 A/B/C。

---

## 安装步骤

### 方式一：AstrBot WebUI 直接安装（推荐）

1. 打开 AstrBot WebUI 管理面板 → **插件管理** → **安装插件**。
2. 输入本仓库地址：
   ```text
   https://github.com/Miraculy/phi-plugin-astr
   ```
3. 安装并启用插件。

### 方式二：手动克隆到插件目录

```bash
cd <AstrBot根目录>/data/plugins
git clone --depth=1 https://github.com/Miraculy/phi-plugin-astr.git
```

重启或重载 AstrBot 插件即可识别。

### 首次启动与曲绘下载

1. **自动安装 Node.js 依赖**：首次启动时若插件目录缺少 `node_modules`，插件会在后台自动执行 `pnpm install --prod --frozen-lockfile --ignore-scripts`（无 `pnpm` 时回退 `npm install --omit=dev --ignore-scripts`），不会阻塞 AstrBot 启动。
   - 国内网络可在 WebUI 插件配置中将 `npm_registry` 设为 `https://registry.npmmirror.com`，然后管理员发送 `/phi_install` 或重载插件。
2. **检查运行状态**：管理员发送 `/phi_status` 查看 Node.js 版本、已加载模块数、实际使用的渲染后端、Chromium 路径与数据目录。
3. **下载高清曲绘（强烈建议）**：管理员发送以下指令将曲绘仓库拉取到插件数据目录（`original_ill/`），否则部分曲绘需走在线源或显示缺失：
   ```text
   /phi downill
   ```

---

## WebUI 配置说明

在 AstrBot WebUI 的插件配置页中可直接管理以下设置（定义见 [`_conf_schema.json`](./_conf_schema.json)）：

### 基础与运行配置

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `cmdhead` | `"phi"` | 指令头（不包含 `/` 或 `#`，支持正则，留空表示无需命令头） |
| `render_backend` | `"auto"` | 渲染后端：`auto`（自动检测）/ `playwright` / `puppeteer` / `shotium` |
| `node_executable` | `""` | 自定义 `node` 可执行文件路径，留空自动探测 PATH 与常见 NVM 目录 |
| `auto_install_node_deps` | `true` | 缺少 `node_modules` 时首次启动自动安装 Node.js 生产依赖 |
| `npm_registry` | `""` | 自定义 npm 镜像源（如 `https://registry.npmmirror.com`） |
| `chromium_path` | `""` | 自定义 Chrome/Chromium 路径，留空自动探测 Playwright 缓存与系统浏览器 |
| `allow_plain_prefix_in_private` | `true` | 私聊中允许省略 `/` 或 `#` 直接输入 `phi b30`、`phi help` |
| `block_after_handled` | `true` | Phi-Plugin 命中并处理消息后调用 `event.stop_event()`，避免触发后续 LLM 回复 |

### 分组配置

- **`render_settings`（渲染与出图设置）**：`renderScale`、`randerQuality`、`timeout`、`waitingTimeout`、`renderQueueLimit`、`renderNum`、`B19MaxNum`、`listScoreMaxNum`、`WordB19Img`、`WordSuggImg` 等。
- **`system_settings`（系统与 API 设置）**：`defaultGlobal`（默认国际服）、`onLinePhiIllUrl`、`githubProxy`、`downIllUrl`、`TapTapLoginQRcode`、`SimpleBindReply`、`MergeImageWithText`、`openPhiPluginApi`、`enableCustomThemeApi`、`enableScoreStatisticsApi`、`enableOnlineScoreApi`、`enableAliasSyncTask`、`mutiNickWaitTimeOut`、`otherinfo` 等。
- **`game_settings`（小游戏设置）**：猜曲绘、开字母、提示猜歌、弗一把、猜 RKS 的全部冷却、难度、超时与提示参数。
- **`api_credentials`（API 内部凭据）**：`apiBotClientId`、`apiBotClientSecret`、`apiBotSecretVersion`（开启联合查分 API 后由系统自动签发并写回配置）。

---

## 常用指令

以下示例基于默认命令头 `cmdhead = "phi"`；`/` 与 `#` 均可触发，私聊开启 `allow_plain_prefix_in_private` 后也可省略前缀直接发送 `phi ...`。

### AstrBot 插件管理指令（仅管理员）

| 指令 | 说明 |
| --- | --- |
| `/phi_status` | 查看插件运行状态、版本、Node.js 环境、渲染后端、Chromium 路径与数据目录 |
| `/phi_reload` | 热重载配置并重启 Node.js 运行时桥接 |
| `/phi_install` | 手动安装或修复 Node.js 生产依赖并启动插件 |

### 账号绑定与查分

| 指令 | 说明 |
| --- | --- |
| `/phi help` | 生成并查看完整 Phigros 指令帮助图 |
| `/phi tkhelp` | 查看 `sessionToken` 获取与绑定说明 |
| `/phi bind <sessionToken\|qrcode>` | 绑定 Phigros 云存档（支持国服/国际服，如 `cnbind` / `gbbind`） |
| `/phi unbind` | 清除本地保存的凭据、存档与历史记录（需二次确认） |
| `/phi update` | 更新云存档并查看本次分数变化 |
| `/phi b30` / `/phi pgr` / `/phi rks` | 生成 B30 成绩图（支持 `/phi b<N>`、`/phi p30`、`/phi x30`、`/phi fc30`、`杠phi ab30`） |
| `/phi analysis` | B30 谱面标签实力分析（需开启查分统计 API） |
| `/phi score <曲名>` | 查询单曲成绩与推分建议 |
| `/phi suggest` | 查询可使 RKS +0.01 的推分建议 |
| `/phi info` | 查询个人统计信息 |
| `/phi lvsco <定数> [难度]` / `/phi list ...` | 按定数/ACC/评级区间筛选统计成绩 |
| `/phi chap <章节\|help>` | 查询章节成绩 |
| `/phi ahv <定数> [-v 版本]` / `/phi 理论分表 [-v 版本]` | 查询定数成绩表 / 指定版本理论 RKS 分表 |
| `/phi hisb30` / `/phi lmtacc <ACC>` / `/phi 越30` | 历史 B30 变化 / 限制 ACC 算分 / 越级分表 |
| `/phi best <N>` | 文字版 B(N) 成绩 |
| `/phi ranklist [名次]` / `/phi rankfind <rks>` | 本地 RKS 排行榜与排名查询 |

### 曲库图鉴、主题与娱乐

| 指令 | 说明 |
| --- | --- |
| `/phi song <曲名>` / `/phi chart <曲名> [难度]` / `/phi ill <曲名>` | 曲目图鉴、谱面详情与曲绘查询 |
| `/phi search <条件>` / `/phi table <定数>` / `/phi difHis` | 按 BPM/定数/物量检索曲库、查询定数表与历史定数 |
| `/phi rand [定数] [难度]` / `/phi randclg [课题值]` | 随机抽曲 / 随机课题 |
| `/phi alias <曲名>` / `/phi tag` / `/phi settag` / `/phi cmt` | 别名、谱面标签与曲目评论 |
| `/phi market` / `/phi theme [编号]` / `/phi myset` | 主题市场浏览、切换绘图主题与个人设置 |
| `/phi sign` / `/phi task` / `/phi retask` / `/phi jrrp` / `/phi data` | 签到、任务、今日人品与 Data 查询 |

### 群聊互动小游戏

| 指令 | 说明 |
| --- | --- |
| `/phi guess [-l 0-3]` | 猜曲绘（直接发送曲名作答，`/phi ans` 公布答案） |
| `/phi ltr` | 开字母猜曲（`/开 <字母>` 翻开字母，`/第n个 <曲名>` 作答，`/phi ans` 结束） |
| `/phi tipgame` | 提示猜曲（`/phi tip` 获取下一条提示，直接发送曲名作答） |
| `/phi 弗一把 [难度] [定数]` / `/phi fib` | 弗一把属性对比猜歌（直接发送曲名作答） |
| `/phi grks` / `/phi grks match` | 猜 RKS 单机与跨群匹配（`/phi grks <数值>` 猜测，`/phi grks lb` 排行榜） |

### Phigros 管理员指令（对应 AstrBot 管理员权限）

| 指令 | 说明 |
| --- | --- |
| `/phi downill` / `/phi 下载曲绘` | 克隆或更新高清曲绘库到数据目录 |
| `/phi set<配置项><值>` | 聊天内修改 `phi-plugin` 配置（自动同步写回 AstrBot 配置） |
| `/phi ban <功能>` / `/phi unban <功能>` | 按群禁用或恢复指定功能模块（支持 `all`、`help`、`bind`、`b19`、`song`、`guessgame`、`ltrgame` 等） |
| `/phi backup [back]` / `/phi restore` | 备份或从插件数据目录的 `backup/` 还原用户存档 |
| `/phi setnick <原名>---><别名>` / `/phi delnick <别名>` | 添加或删除本地曲目别名 |
| `/phi repu` | 重启渲染器实例 |
| `/phi 获取Bot认领链接` / `/phi 重置API Bot身份` | 联合查分 API Bot 认领与身份管理（建议私聊使用） |

> 完整指令列表与 API 专项指令可在安装后发送 `/phi help` 与 `/phi apihelp` 查看。

---

## 数据持久化目录结构

在 AstrBot 中运行插件时，所有运行期可变数据均由 `StarTools.get_data_dir()` 统一管理（通常位于 `<AstrBot>/data/plugin_data/astrbot_plugin_phi/`）：

```text
<StarTools.get_data_dir()>/
├─ config/               # 运行期 YAML 配置（config.yaml / nickconfig.yaml / banGroup.yaml / otherinfo.yaml）
├─ saveData/             # 本地用户存档数据
├─ apiSaveData/          # 联合查分 API 存档缓存
├─ pluginData/           # 用户娱乐数据（签到、Notes、主题偏好等）
├─ otherData/            # 曲目评论、谱面标签等扩展数据
├─ backup/               # /phi backup 与 /phi restore 使用的备份压缩包目录
├─ original_ill/         # /phi downill 下载的高清曲绘仓库
├─ temp/                 # 临时编译 HTML、渲染图片与发送缓存
├─ redis_store.json      # 持久化 Redis/ZSet 缓存（排行榜、Token 映射等）
└─ session_origins.json  # 平台会话 unified_msg_origin 映射（供主动通知与私聊推送）
```

---

## 常见问题与平台差异说明

1. **提示缺少 Node.js 或安装依赖失败**
   - 确认运行 AstrBot 的环境已安装 Node.js ≥ 18（执行 `node -v` 验证）；如在 Docker 中，请使用含 Node.js 的镜像或在容器内安装 `nodejs`。
   - 若网络拉取 npm 缓慢，在 WebUI 设置 `npm_registry` 为 `https://registry.npmmirror.com` 后发送 `/phi_install`。
2. **发图提示“渲染失败”或缺少浏览器**
   - 发送 `/phi_status` 检查 `实际渲染器`、`Python Playwright` 与 `Chromium 路径`。
   - 推荐在 AstrBot 的 Python 环境中执行 `pip install playwright && playwright install chromium`，或安装系统 Chromium 并在配置中指定 `chromium_path`。
3. **群聊指令与 AstrBot 唤醒前缀冲突**
   - 插件同时兼容 AstrBot 剥离 `wake_prefix`（如默认 `/`）后的消息以及保留 `#`/`/` 前缀的原始消息；命中 Phi 指令且 `block_after_handled=true` 时会自动调用 `event.stop_event()`，不会触发大模型回复。
   - 若开启了开字母/猜曲绘等游戏，仅当前进行中游戏的群聊会接收答题消息；未开局时的普通群聊不会受影响。
4. **跨聊天平台能力差异**
   - 消息自动撤回（如猜曲绘 `GuessTipRecall`）依赖底层适配器支持（如 OneBot/aiocqhttp 的 `delete_msg`），不支持撤回的平台会自动忽略。
   - 主动私聊与跨群通知（如猜 RKS 匹配）依赖 `session_origins.json` 中记录过的 `unified_msg_origin` 或平台标准私聊路由。

---

## 本地开发与测试

```bash
# 安装 Node.js 开发与测试依赖
pnpm install --frozen-lockfile --ignore-scripts

# 运行 AstrBot Node.js 平台适配单元测试
node --test --test-force-exit tests/astrbotPlatform.test.js

# 运行 Python 单元测试与 Python ↔ Node 真实端到端集成测试
python3 -m unittest -v tests/test_astrbot_bridge.py
```

---

## 致谢与免责声明

- 本项目基于 [**Catrong/phi-plugin**](https://github.com/Catrong/phi-plugin) 重构适配 [**AstrBot**](https://github.com/AstrBotDevs/AstrBot)，核心业务逻辑、模板与曲库数据版权归原项目及各位贡献者所有，遵循仓库内 [`LICENSE`](./LICENSE) 协议。
- 云存档功能由 [7aGiven/PhigrosLibrary](https://github.com/7aGiven/PhigrosLibrary) 改写而来；谱师数据参考 [DP-Tool](https://daogemm.github.io/)；谱面标签分类参考 [空游的小站](https://kyou.net.cn/)。
- 本插件为非官方开源工具，与南京鸽游网络有限公司及 Phigros 官方无任何授权、合作或运营关系，仅供学习与小范围交流使用，请勿用于任何商业盈利用途。
