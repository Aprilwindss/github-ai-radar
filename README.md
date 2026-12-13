# 🚀 GitHub AI Radar — 定时拉取 GitHub 热门 AI 工程项目

一个轻量、免费、零服务器的 Python 自动化项目：通过 **GitHub Actions** 每天 **北京时间 09:30 左右** 自动抓取 GitHub 热门 AI 工程项目，按日历规则智能分档推送响应式 HTML 邮件。

## 推送维度与日历规则（北京时间）

| 触发日期 | 推送类型 | 内容与条数 | 说明 |
| :--- | :--- | :--- | :--- |
| **每月 1 号**（最高优先级） | 🌙 过去一个月月报 | 过去 30 天 Top 10（共 10 条） | 不再推送周报与日报（若恰逢周一同步清空去重记录） |
| **每周一**（非每月 1 号） | 📅 过去一周周报 | 过去 7 天 Top 10（共 10 条） | 不再推送日报，并自动清空 `sent_history.json` |
| **其余日期**（周二~周日且非 1 号） | 🤖 每日热门日报 | 昨天 Top 5 + 前三天 Top 5（共 10 条） | 自动忽略本周已推仓库（两栏之间也不重复），空缺顺延补齐 |

> **日报去重规则**：通过 `sent_history.json` 记录本周已推送仓库（GitHub Actions 自动回写），每周一自动清空重置，确保周二至周日每天收到的 10 个项目全不重复。周报与月报为汇总榜单，不受去重限制。

## 数据源与筛选机制

1. **双源融合**：同时拉取 **GitHub Trending 飙升榜** 与 **GitHub Search API 近期新创建高 Star AI 仓库**，按近期增速、Star 底座与双榜命中加权综合排序。
2. **聚焦工程实战**：覆盖 LLM、AI Agent、MCP、RAG、Coding Agent、多模态、推理/微调框架与 AI 应用，自动剔除 `awesome-*` 列表合集以及纯教程/书籍/面试题库类仓库。
3. **可选 LLM 中文解读（带零成本降级）**：配置 `LLM_API_KEY`（支持 DeepSeek、智谱 GLM、SiliconFlow、OpenAI 等兼容接口）时，自动结合 README 生成中文亮点摘要；留空则零成本直接展示仓库原简介与核心数据。

## 项目结构

```text
github-ai-radar/
├── .github/
│   └── workflows/
│       └── daily.yml       # GitHub Actions 定时任务（UTC 01:27 ≈ 北京时间 09:30）
├── .env.example            # 本地环境变量模板
├── .gitignore              # 忽略 .env、预览 HTML 与虚拟环境
├── main.py                 # 核心抓取、过滤、周内去重、LLM 解读与 HTML 邮件发送
├── requirements.txt        # 轻量依赖（requests / beautifulsoup4 / python-dotenv）
├── sent_history.json       # 本周日报已推送去重记录（每周一自动清空，Actions 自动回写）
└── README.md               # 使用与部署说明
```

## 本地快速测试

```powershell
# 1. 创建并激活虚拟环境（Python 3.10+）
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. 安装依赖
pip install -r requirements.txt

# 3. 本地预览排版（不发邮件，生成 preview_*.html 双击用浏览器打开）
python main.py --dry-run --mode daily     # 预览日报（昨天 Top 5 + 前三天 Top 5）
python main.py --dry-run --mode weekly    # 预览周报（过去一周 Top 10）
python main.py --dry-run --mode monthly   # 预览月报（过去一个月 Top 10）

# 4. 复制 .env.example 为 .env，填入 QQ 邮箱及授权码后测试真实发信
Copy-Item .env.example .env
python main.py
```

## GitHub Actions 部署配置（Repository Secrets）

推送到你的 GitHub 仓库后，在 **Settings -> Secrets and variables -> Actions -> New repository secret** 中配置（邮箱 Secret 与 `ai-daily-news` 命名一致，可直接复用）：

| Secret 名称 | 必填 | 示例值 | 说明 |
| :--- | :---: | :--- | :--- |
| `SENDER_EMAIL` | 是 | `123456789@qq.com` | 发件人 QQ 邮箱 |
| `SENDER_AUTH_CODE` | 是 | `abcdefghijklmnop` | QQ 邮箱 16 位 SMTP 授权码 |
| `RECEIVER_EMAIL` | 是 | `me@qq.com` | 收件人邮箱（多个用英文逗号分隔） |
| `SMTP_HOST` | 否 | `smtp.qq.com` | 默认 `smtp.qq.com` |
| `SMTP_PORT` | 否 | `465` | 默认 `465` |
| `LLM_API_KEY` | 否 | `sk-xxxx` | 可选，配置后开启中文亮点解读；留空零成本降级 |
| `LLM_BASE_URL` | 否 | `https://api.deepseek.com/v1` | 可选，任意 OpenAI 兼容接口地址 |
| `LLM_MODEL` | 否 | `deepseek-chat` | 可选，模型名称 |

> `GITHUB_TOKEN` 由 GitHub Actions 自动注入，无需手动配置。配置完成后可进入 **Actions -> GitHub AI Radar Digest -> Run workflow** 手动选择 `mode` 和 `dry_run` 立即测试。
