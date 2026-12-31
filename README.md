# Danbooru Multilingual Tags MCP Server

[![Release](https://img.shields.io/github/v/release/2786886095/danbooru-multilingual-tags-mcp?label=词库版本)](https://github.com/2786886095/danbooru-multilingual-tags-mcp/releases)
[![Tags](https://img.shields.io/badge/非画师标签-511%2C888%20条-2563eb)](#数据规模与亮点)
[![Taxonomy](https://img.shields.io/badge/三级分类-20大类%20%2F%2072二级%20%2F%20661三级-0f766e)](#数据规模与亮点)
[![License](https://img.shields.io/badge/License-MIT-green)](LICENSE)

一套面向 **AI 绘画工作流（NovelAI / Stable Diffusion WebUI / Forge / ComfyUI）** 与 **AI 编程/写作 Agent** 的 **Danbooru 全量非画师四语标签 MCP 服务**，让任何支持 MCP 协议的客户端（Antigravity、Claude Desktop、Cursor、Codex、Cline、Windsurf 等）直接毫秒级检索 **511,888 条** Danbooru 标签，告别瞎编 tag、多义词翻车和爆上下文 Token。

---

## 数据规模与亮点

- **全量去画师纯净词库（截至 `2026-12-31`）**：完整收录 **511,888 条** 活跃非画师标签（`general 110,160`、`copyright 56,565`、`character 344,081`、`meta 1,082`），涵盖全站 **4.95 亿次** 真实打标热度，严格剔除画师名。
- **英 / 简中 / 繁中 / 日语 / 韩语五栏跨语互查**：内置 SQLite **FTS5 `trigram`** 全文索引 + B-Tree 精确索引，支持中/繁/日/韩/英/别名/释义毫秒级检索，按「精确命中 > 前缀命中 > 主名包含 > 释义/别名包含」与热度降序排序。
- **MECE 三级细化分类**：20 个一级领域 → 72 个二级主题 → 661 个三级细类，支持 AI 像查词典目录一样按主题发散挑选发型、瞳色、服饰、姿态、镜头、光影与角色。
- **生图提示词防翻车校验**：
  - 内置 `get_tag_detail` 防多义词误用（如 `collar` = 颈圈、`cuffs` = 手铐、`bangs` = 刘海、`ahoge` = 呆毛）；
  - 内置 `format_prompt` 自动适配 **NovelAI** 与 **SD WebUI / ComfyUI** 格式，精确保护 Danbooru 真实颜文字（`^_^`、`>_<`、`0_0`、`3_3`、`<|>_<|>` 等），幂等转义字面括号 `\(` `\)`，并自动标出拼写错误/幻觉 tag、元标签与极冷门词。
- **开箱即用 + 国内镜像自动竞速加速**：首次启动自动并发测速内置国内 GitHub Release 加速节点（`cdn.gh-proxy.org`、`hk.gh-proxy.org`、`edgeone.gh-proxy.org`、`gh-proxy.org`、`gh-proxy.com`、`ghproxy.net`）与 GitHub 直连，择优下载并支持断点续传 + **双 SHA256 严格校验**（压缩包与解压后 SQLite 均核验，防节点异常/篡改），缓存后全程离线毫秒级响应。

---

## 离线人工整理包直接下载（不需要配置 MCP 也能用）

如果你只想在电脑上查词、用 Excel 筛选或导入 SD WebUI / ComfyUI 自动补全插件，可直接前往 **[GitHub Releases](https://github.com/2786886095/danbooru-multilingual-tags-mcp/releases/latest)** 下载：

- **`danbooru-multilingual-tags-zh-pack-2026-12-31.zip`**（`~277 MB`，解压后即为 `D站全量标签四语词典（中文整理版）`，包含：离线双击可视化网页检索器、72 张分用途 Excel 表格、7 档使用量统计表、SD/ComfyUI TagComplete 自动补全词库、`AI调用与检索指南_AGENTS.md`）
  - 国内高速镜像直链：[cdn.gh-proxy.org 加速下载](https://cdn.gh-proxy.org/https://github.com/2786886095/danbooru-multilingual-tags-mcp/releases/download/v2026.12.31/danbooru-multilingual-tags-zh-pack-2026-12-31.zip) ｜ [hk.gh-proxy.org 备用加速](https://hk.gh-proxy.org/https://github.com/2786886095/danbooru-multilingual-tags-mcp/releases/download/v2026.12.31/danbooru-multilingual-tags-zh-pack-2026-12-31.zip)
- **`danbooru-tags-mcp-db-2026-12-31.sqlite.gz`**（`~174 MB`，MCP 服务专用预构建 SQLite+FTS5 数据库）
  - 国内高速镜像直链：[cdn.gh-proxy.org 加速下载](https://cdn.gh-proxy.org/https://github.com/2786886095/danbooru-multilingual-tags-mcp/releases/download/v2026.12.31/danbooru-tags-mcp-db-2026-12-31.sqlite.gz) ｜ [edgeone.gh-proxy.org 备用加速](https://edgeone.gh-proxy.org/https://github.com/2786886095/danbooru-multilingual-tags-mcp/releases/download/v2026.12.31/danbooru-tags-mcp-db-2026-12-31.sqlite.gz)

---

## MCP 服务快速接入（推荐 `uvx` 一键启动）

### 前置要求
安装 [uv](https://docs.astral.sh/uv/)（Python 3.10+ 会自动托管，无需手动配置虚拟环境）。

### 方式一：通过 `uvx` 直接从 GitHub 运行（零手动克隆）

#### Antigravity（`~/.gemini/config/mcp_config.json`） / Claude Desktop / Cursor
```json
{
  "mcpServers": {
    "danbooru-tags": {
      "command": "uvx",
      "args": [
        "--from",
        "git+https://github.com/2786886095/danbooru-multilingual-tags-mcp.git",
        "danbooru-tags-mcp"
      ]
    }
  }
}
```

> **提示（国内网络免翻墙自动加速）**：
> - 首次启动默认启用 `auto` 模式：自动并发测速 6 个国内加速镜像节点与 GitHub 直连，挑选最快可用节点下载（支持 HTTP Range 断点续传 + 双重 SHA256 校验，失败自动顺延切换下一节点），下载后缓存在 `~/.danbooru-tags-mcp/`，之后永久离线秒启。
> - 建议首次使用前在终端预下载数据库（国内可叠加清华 PyPI 源与 `--mirror cn` 强制优先国内节点）：
> ```bash
> # Windows PowerShell（全链路国内加速）
> $env:UV_INDEX_URL="https://pypi.tuna.tsinghua.edu.cn/simple"
> uvx --from git+https://cdn.gh-proxy.org/https://github.com/2786886095/danbooru-multilingual-tags-mcp.git danbooru-tags-mcp --mirror cn --download-only
>
> # macOS / Linux（全链路国内加速）
> UV_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple \
>   uvx --from git+https://cdn.gh-proxy.org/https://github.com/2786886095/danbooru-multilingual-tags-mcp.git danbooru-tags-mcp --mirror cn --download-only
> ```
> - 如需查看当前网络到各加速节点的实时延迟，运行：
> ```bash
> uvx --from git+https://github.com/2786886095/danbooru-multilingual-tags-mcp.git danbooru-tags-mcp --probe-mirrors
> ```

### 方式二：国内纯镜像 `mcp_config.json` 配置（免科学上网）

```json
{
  "mcpServers": {
    "danbooru-tags": {
      "command": "uvx",
      "args": [
        "--from",
        "git+https://cdn.gh-proxy.org/https://github.com/2786886095/danbooru-multilingual-tags-mcp.git",
        "danbooru-tags-mcp",
        "--mirror",
        "cn"
      ],
      "env": {
        "UV_INDEX_URL": "https://pypi.tuna.tsinghua.edu.cn/simple"
      }
    }
  }
}
```

### 方式三：本地仓库 + 本地数据库（0 网络依赖，极速启动）

```bash
git clone https://github.com/2786886095/danbooru-multilingual-tags-mcp.git
cd danbooru-multilingual-tags-mcp
```

在客户端 `mcp_config.json` 中配置：

```json
{
  "mcpServers": {
    "danbooru-tags": {
      "command": "uv",
      "args": [
        "run",
        "--directory",
        "/path/to/danbooru-multilingual-tags-mcp",
        "danbooru-tags-mcp",
        "--db",
        "/path/to/danbooru-tags-mcp-db-2026-12-31.sqlite"
      ]
    }
  }
}
```

### 环境变量说明

| 环境变量 | 说明 |
| :--- | :--- |
| `DANBOORU_TAGS_DB` | 直接指定本地 `.sqlite` 数据库绝对路径（最高优先级，完全离线） |
| `DANBOORU_TAGS_MIRROR` | 下载镜像模式：`auto`（默认，国内镜像与 GitHub 自动并发测速择优）、`cn`（优先国内镜像节点）、`direct`（仅直连 GitHub），或自定义镜像前缀（如 `https://cdn.gh-proxy.org/`） |
| `DANBOORU_TAGS_DB_URL` | 直接指定完整 `.sqlite.gz` 下载 URL（最高网络优先级，覆盖 `--mirror`） |
| `DANBOORU_TAGS_CACHE_DIR` | 自定义自动下载缓存目录（默认 `~/.danbooru-tags-mcp`） |

---

## 提供的 6 个 MCP 工具与 2 个资源

| 工具名称 | 功能与典型用法 |
| :--- | :--- |
| `search_tags` | 多语检索 511,888 条标签（支持空格分词如 `"long hair"`、`"白发 红瞳"`、`"雷电将军"`）；默认查 `作品数 >= 100` 且排除元标签，查冷门词传 `full=True`（自动降至 `min_count=1`） |
| `get_tag_detail` | 批量查询最多 50 个英文标签的四语译文、中文用法说明（防多义词误用）、热度排名、三级分类与别名 |
| `list_taxonomy` | 浏览/检索 20 个一级分类、72 个二级分类或 661 个三级细类（含条数与热门代表词） |
| `browse_category` | 按一级/二级/三级分类或 `bucket_id` 分页浏览该主题下的高频标签，适合发散写提示词 |
| `format_prompt` | 一键将一组 tags 格式化为 **NovelAI** / **SD WebUI** / **ComfyUI** / **raw** 提示词：保护真实颜文字、幂等转义括号，并自动校验未知词、元标签、低频词与释义提醒 |
| `get_dictionary_stats` | 查询当前词库版本（`2026-12-31`）、511,888 总量、7 档使用量金字塔与数据库路径 |

- **MCP Resources**：`danbooru://stats`（词库统计 JSON）、`danbooru://guide`（Agent 检索与提示词规范速查）。

---

## 开发与测试

```bash
uv run python tests/test_mcp_server.py
```

---

## 交流与反馈

- 💬 AI 绘画交流 & 词库后续更新 QQ 群：**`921985070`**
- 欢迎在 [Issues](https://github.com/2786886095/danbooru-multilingual-tags-mcp/issues) 提交词条翻译修正、分类优化或 MCP 新工具建议。
