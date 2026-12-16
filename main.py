#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
GitHub AI Radar — 定时拉取 GitHub 热门 AI 工程项目并发送响应式 HTML 邮件

推送维度与日历规则（按北京时间 UTC+8 自动判断）：
- 每月 1 号（最高优先级）：推送「过去一个月」Top 10（不发周报/日报）
- 每周一（非每月 1 号）：推送「过去一周」Top 10（不发日报）
- 其余日期（周二~周日且非 1 号）：正常日报，推送「昨天」Top 5 + 「前三天」Top 5（允许重复，共 10 条）

数据源：
- 双源融合：GitHub Trending 飙升榜 + GitHub Search API 近期新创建高 Star AI 仓库
- 聚焦工程与实战工具，自动过滤 awesome-* 列表及纯教程/书籍/文档类仓库
- 可选接入 OpenAI 兼容 LLM 生成中文亮点解读，未配置时自动零成本降级
"""

from __future__ import annotations

import argparse
import html
import json
import logging
import math
import os
import re
import smtplib
import ssl
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv

# ==============================================================================
# 基础常量与日志配置
# ==============================================================================

BEIJING_TZ = timezone(timedelta(hours=8))
REQUEST_TIMEOUT = 20
HISTORY_FILE = Path(__file__).resolve().parent / "sent_history.json"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("github-ai-radar")

# ==============================================================================
# AI 领域匹配与降噪过滤规则
# ==============================================================================

AI_TOPICS = {
    "ai",
    "ai-agent",
    "ai-agents",
    "agent",
    "agents",
    "agentic",
    "agentic-ai",
    "multi-agent",
    "llm",
    "llms",
    "large-language-models",
    "large-language-model",
    "generative-ai",
    "genai",
    "artificial-intelligence",
    "machine-learning",
    "deep-learning",
    "mcp",
    "mcp-server",
    "model-context-protocol",
    "rag",
    "langchain",
    "langgraph",
    "llamaindex",
    "openai",
    "chatgpt",
    "claude",
    "claude-code",
    "anthropic",
    "gemini",
    "deepseek",
    "qwen",
    "ollama",
    "vllm",
    "sglang",
    "comfyui",
    "stable-diffusion",
    "diffusion",
    "multimodal",
    "vlm",
    "tts",
    "asr",
    "whisper",
    "speech-recognition",
    "text-to-speech",
    "text-to-image",
    "text-to-video",
    "coding-agent",
    "code-agent",
    "vibe-coding",
    "computer-use",
    "browser-use",
    "fine-tuning",
    "lora",
    "rlhf",
    "quantization",
    "huggingface",
    "transformers",
    "vector-database",
    "embedding",
    "embeddings",
}

AI_KEYWORD_PATTERNS = [
    re.compile(
        r"\b("
        r"llm|llms|large language model|ai agent|ai agents|agentic|multi-agent|"
        r"mcp|model context protocol|rag|retrieval-augmented|"
        r"claude|claude-code|anthropic|openai|chatgpt|gpt-4|gpt-5|gpt4|gpt5|"
        r"gemini|deepseek|qwen|llama|mistral|ollama|vllm|sglang|mlx|"
        r"langchain|langgraph|llamaindex|crewai|autogen|dify|coze|"
        r"comfyui|stable diffusion|diffusion|flux|multimodal|vlm|"
        r"whisper|tts|text-to-speech|text-to-image|text-to-video|speech-to-text|"
        r"coding agent|code agent|vibe coding|computer use|browser use|"
        r"fine-tuning|finetuning|lora|qlora|rlhf|grpo|gguf|quantization|"
        r"huggingface|transformers|vector database|embedding|rerank|"
        r"generative ai|genai|artificial intelligence|machine learning|deep learning|"
        r"neural network|copilot|openclaw|cursor|windsurf|antigravity"
        r")\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(大模型|智能体|人工智能|多模态|知识库|文生图|文生视频|语音合成|语音识别|模型微调|推理引擎|向量数据库)"
    ),
]

# 仅在较明确语境下作为 AI 关键词（防止普通项目误匹配）
AI_SOFT_PATTERN = re.compile(r"\b(ai|ml|nlp|cv|ocr|asr)\b", re.IGNORECASE)

# 降噪：纯列表合集 / 纯教程 / 书籍 / 面试题库 / 资料汇总
NOISE_NAME_PATTERN = re.compile(
    r"(^awesome[-_]|[-_]awesome$|awesome-list|curated-list|"
    r"roadmap|interview|leetcode|cheatsheet|cheat-sheet|"
    r"tutorial|tutorials|course|courses|bootcamp|textbook|handbook|ebook|"
    r"papers?[-_]list|reading[-_]list|prompts?[-_](list|collection|library)|"
    r"study[-_]notes|learning[-_]notes)",
    re.IGNORECASE,
)

NOISE_DESC_PATTERN = re.compile(
    r"(\b(awesome list|curated list|a list of|collection of|resources for|"
    r"study notes|interview questions|cheat sheet|roadmap for|free books?|"
    r"reading list|paper list|papers list|tutorial for beginners|step-by-step course)\b|"
    r"(学习路线|面试题|教程合集|资料汇总|资源汇总|论文合集|书单|提示词合集|精选列表|导航站))",
    re.IGNORECASE,
)

ENGINEERING_HINT_PATTERN = re.compile(
    r"(\b(cli|sdk|api|server|client|framework|engine|runtime|tool|toolkit|"
    r"platform|app|application|library|plugin|extension|ide|editor|proxy|"
    r"workflow|automation|pipeline|database|index|compiler|agent|mcp|bot|"
    r"orchestrator|sandbox|gateway|daemon|service)\b|"
    r"(框架|引擎|工具|平台|插件|客户端|服务端|命令行|自动化|工作流|应用|助手))",
    re.IGNORECASE,
)

CODE_LANGUAGES = {
    "Python",
    "TypeScript",
    "JavaScript",
    "Rust",
    "Go",
    "C++",
    "C",
    "Java",
    "C#",
    "Swift",
    "Kotlin",
    "Dart",
    "Ruby",
    "PHP",
    "Shell",
    "Zig",
    "Elixir",
    "Scala",
    "Lua",
    "Vue",
    "Svelte",
    "CUDA",
    "Jupyter Notebook",
}

CATEGORY_RULES: List[Tuple[str, re.Pattern[str]]] = [
    ("MCP 工具", re.compile(r"\b(mcp|model context protocol|mcp-server)\b", re.I)),
    (
        "编程助手",
        re.compile(
            r"\b(coding agent|code agent|claude-code|vibe coding|copilot|cursor|ide|code review|swe-bench)\b",
            re.I,
        ),
    ),
    (
        "AI Agent",
        re.compile(
            r"(\b(agent|agents|agentic|multi-agent|browser use|computer use|crewai|autogen|langgraph|openclaw)\b|智能体)",
            re.I,
        ),
    ),
    (
        "RAG / 检索",
        re.compile(
            r"(\b(rag|retrieval|vector|embedding|rerank|knowledge graph|llamaindex)\b|知识库|向量)",
            re.I,
        ),
    ),
    (
        "多模态",
        re.compile(
            r"(\b(multimodal|vlm|diffusion|comfyui|flux|tts|asr|whisper|voice|audio|video|image|ocr)\b|多模态|语音|文生图|文生视频)",
            re.I,
        ),
    ),
    (
        "推理 / 训练",
        re.compile(
            r"(\b(vllm|sglang|ollama|gguf|mlx|inference|quantization|fine-tuning|lora|rlhf|grpo|cuda|kernel)\b|推理|微调)",
            re.I,
        ),
    ),
    (
        "AI 应用",
        re.compile(
            r"(\b(chat|ui|webui|desktop|workflow|dify|app|assistant|studio|notebook)\b|工作流|助手|应用)",
            re.I,
        ),
    ),
]


# ==============================================================================
# 数据模型
# ==============================================================================


@dataclass
class RepoItem:
    full_name: str
    url: str
    description: str = ""
    language: str = ""
    stars: int = 0
    forks: int = 0
    stars_period: int = 0
    period_label: str = ""
    topics: List[str] = field(default_factory=list)
    created_at: str = ""  # YYYY-MM-DD
    sources: List[str] = field(default_factory=list)  # ["trending", "search"]
    score: float = 0.0
    category: str = "AI 工具"
    llm_summary: str = ""

    @property
    def owner(self) -> str:
        return self.full_name.split("/", 1)[0] if "/" in self.full_name else ""

    @property
    def repo_name(self) -> str:
        return self.full_name.split("/", 1)[1] if "/" in self.full_name else self.full_name


@dataclass
class ReportSection:
    key: str
    title: str
    subtitle: str
    badge_text: str
    items: List[RepoItem]


# ==============================================================================
# 工具函数
# ==============================================================================


def get_beijing_now() -> datetime:
    return datetime.now(BEIJING_TZ)


def get_iso_week_key(now_bj: datetime) -> str:
    iso_year, iso_week, _ = now_bj.isocalendar()
    return f"{iso_year}-W{iso_week:02d}"


def load_weekly_sent_history(now_bj: datetime) -> Set[str]:
    """
    读取本周已推送的仓库集合（小写 full_name）。
    每周一进入新 ISO 周时自动视为空集合，实现每周一清空一次。
    """
    current_week = get_iso_week_key(now_bj)
    if now_bj.weekday() == 0:
        logger.info("今天是周一（%s），本周去重记录自动清空", current_week)
        return set()

    if not HISTORY_FILE.exists():
        return set()

    try:
        data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("读取 %s 失败，按空记录处理: %s", HISTORY_FILE.name, exc)
        return set()

    stored_week = str(data.get("week") or "")
    if stored_week != current_week:
        logger.info(
            "检测到跨周（记录=%s -> 当前=%s），自动清空去重历史",
            stored_week or "无",
            current_week,
        )
        return set()

    repos = data.get("sent_repos") or []
    result = {str(r).strip().lower() for r in repos if str(r).strip()}
    logger.info("已加载本周（%s）去重历史：%d 个仓库", current_week, len(result))
    return result


def save_weekly_sent_history(
    now_bj: datetime,
    sent_repos: Set[str],
    clear: bool = False,
) -> None:
    """保存或清空本周去重记录到 sent_history.json"""
    current_week = get_iso_week_key(now_bj)
    payload = {
        "week": current_week,
        "updated_at": now_bj.strftime("%Y-%m-%d %H:%M:%S"),
        "sent_repos": [] if clear else sorted(sent_repos),
    }
    HISTORY_FILE.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    if clear:
        logger.info("已清空 %s（周次: %s）", HISTORY_FILE.name, current_week)
    else:
        logger.info(
            "已更新 %s（周次: %s，累计 %d 个仓库）",
            HISTORY_FILE.name,
            current_week,
            len(sent_repos),
        )


def resolve_report_mode(mode_arg: str, now_bj: datetime) -> str:
    """
    根据参数或北京时间日历决定推送模式：
    - 每月 1 号（最高优先级）：monthly（过去一个月 Top 10）
    - 每周一（非每月 1 号）：weekly（过去一周 Top 10）
    - 其余日期：daily（昨天 Top 5 + 前三天 Top 5）
    """
    normalized = (mode_arg or "auto").strip().lower()
    if normalized in {"daily", "weekly", "monthly"}:
        return normalized
    if now_bj.day == 1:
        return "monthly"
    if now_bj.weekday() == 0:
        return "weekly"
    return "daily"


def parse_int(text: str) -> int:
    digits = re.sub(r"[^\d]", "", text or "")
    return int(digits) if digits else 0


def format_number(num: int) -> str:
    if num >= 10000:
        return f"{num / 1000:.1f}k"
    if num >= 1000:
        return f"{num:,}"
    return str(num)


def build_session(github_token: str = "") -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})
    if github_token:
        session.headers.update({"Authorization": f"Bearer {github_token}"})

    # 兼容 Windows 本地代理（如 Clash）被系统注册表识别为 https://127.0.0.1:xxxx 导致 urllib3 2.x 报错的问题
    env_proxies = requests.utils.get_environ_proxies("https://github.com")
    https_proxy = env_proxies.get("https", "")
    if re.match(r"^https://(127\.0\.0\.1|localhost)(:\d+)?/?$", https_proxy, re.I):
        fixed_proxy = re.sub(r"^https://", "http://", https_proxy, flags=re.I)
        session.trust_env = False
        session.proxies = {
            "http": env_proxies.get("http") or fixed_proxy,
            "https": fixed_proxy,
        }

    return session


def is_ai_repo(repo: RepoItem) -> bool:
    topics_lower = {t.lower() for t in repo.topics}
    if topics_lower & AI_TOPICS:
        return True

    combined = f"{repo.full_name} {repo.description} {' '.join(repo.topics)}"
    for pattern in AI_KEYWORD_PATTERNS:
        if pattern.search(combined):
            return True

    # 软关键词（如独立单词 AI / ML / NLP）需避免误伤，只要出现在描述或仓库名中即可
    if AI_SOFT_PATTERN.search(f"{repo.repo_name} {repo.description}"):
        return True

    return False


def is_noise_repo(repo: RepoItem) -> bool:
    name_lower = repo.repo_name.lower()
    desc = repo.description or ""

    # 1. 明确的 awesome / 清单 / 教程 / 面试题库命名
    if NOISE_NAME_PATTERN.search(name_lower):
        return True

    # 2. 描述明确是清单/教程/书单/论文合集，且不含明显工程工具特征
    if NOISE_DESC_PATTERN.search(desc):
        if not (repo.language in CODE_LANGUAGES and ENGINEERING_HINT_PATTERN.search(desc)):
            return True

    # 3. 无编程语言（或纯 Markdown/TeX）且描述不像工具/Skill/框架
    if repo.language in {"", "Markdown", "TeX"}:
        if re.search(r"\b(list|guide|book|notes|prompts|collection|resources|papers)\b", f"{name_lower} {desc}", re.I):
            return True

    return False


def infer_category(repo: RepoItem) -> str:
    text = f"{repo.full_name} {repo.description} {' '.join(repo.topics)}"
    for label, pattern in CATEGORY_RULES:
        if pattern.search(text):
            return label
    return "AI 工程"


# ==============================================================================
# 数据抓取：GitHub Trending + GitHub Search API
# ==============================================================================


def fetch_github_trending(
    session: requests.Session,
    since: str,
    period_label: str,
) -> List[RepoItem]:
    """抓取 GitHub Trending 页面（since: daily | weekly | monthly）"""
    url = f"https://github.com/trending?since={since}"
    logger.info("正在抓取 GitHub Trending (%s): %s", since, url)

    try:
        resp = session.get(
            url,
            headers={"Accept": "text/html,application/xhtml+xml"},
            timeout=REQUEST_TIMEOUT,
        )
        resp.raise_for_status()
    except Exception as exc:
        logger.warning("抓取 GitHub Trending (%s) 失败: %s", since, exc)
        return []

    soup = BeautifulSoup(resp.text, "html.parser")
    results: List[RepoItem] = []

    for article in soup.select("article.Box-row"):
        title_link = article.select_one("h2 a[href]")
        if not title_link:
            continue
        href = (title_link.get("href") or "").strip().strip("/")
        if "/" not in href:
            continue

        desc_el = article.select_one("p")
        description = re.sub(r"\s+", " ", desc_el.get_text(" ", strip=True)) if desc_el else ""

        lang_el = article.select_one('span[itemprop="programmingLanguage"]')
        language = lang_el.get_text(strip=True) if lang_el else ""

        stars_el = article.select_one(f'a[href="/{href}/stargazers"]')
        stars = parse_int(stars_el.get_text(strip=True)) if stars_el else 0

        forks_el = article.select_one(f'a[href="/{href}/forks"]')
        forks = parse_int(forks_el.get_text(strip=True)) if forks_el else 0

        period_el = article.select_one("span.d-inline-block.float-sm-right")
        stars_period = parse_int(period_el.get_text(strip=True)) if period_el else 0

        results.append(
            RepoItem(
                full_name=href,
                url=f"https://github.com/{href}",
                description=description,
                language=language,
                stars=stars,
                forks=forks,
                stars_period=stars_period,
                period_label=period_label,
                sources=["trending"],
            )
        )

    logger.info("GitHub Trending (%s) 解析到 %d 个原始仓库", since, len(results))
    return results


def fetch_github_search_ai(
    session: requests.Session,
    since_days: int,
    min_stars: int,
    period_label: str,
    now_bj: datetime,
    per_query: int = 30,
) -> List[RepoItem]:
    """
    通过 GitHub Search API 抓取近 N 天新创建的高 Star AI 仓库。
    严格控制每条查询不超过 5 个 OR，避免触发 GitHub Search 语法限制。
    """
    since_date = (now_bj - timedelta(days=since_days)).strftime("%Y-%m-%d")
    queries = [
        f'(llm OR "ai agent" OR mcp OR rag OR langchain OR ollama) in:name,description,topics created:>={since_date} stars:>={min_stars}',
        f'(claude OR gemini OR deepseek OR openai OR "coding agent" OR multimodal) in:name,description,topics created:>={since_date} stars:>={min_stars}',
    ]

    api_url = "https://api.github.com/search/repositories"
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    seen: Dict[str, RepoItem] = {}

    for idx, query in enumerate(queries, start=1):
        params = {
            "q": query,
            "sort": "stars",
            "order": "desc",
            "per_page": per_query,
        }
        try:
            resp = session.get(api_url, headers=headers, params=params, timeout=REQUEST_TIMEOUT)
            if resp.status_code == 403:
                logger.warning("GitHub Search API 触发限流（第 %d 条查询），建议配置 GITHUB_TOKEN", idx)
                break
            resp.raise_for_status()
            payload = resp.json()
        except Exception as exc:
            logger.warning("GitHub Search API 第 %d 条查询失败: %s", idx, exc)
            continue

        for item in payload.get("items", []):
            full_name = item.get("full_name") or ""
            if not full_name or item.get("fork") or item.get("archived"):
                continue

            created_raw = item.get("created_at") or ""
            created_date = created_raw[:10] if len(created_raw) >= 10 else ""
            stars = int(item.get("stargazers_count") or 0)

            repo = RepoItem(
                full_name=full_name,
                url=item.get("html_url") or f"https://github.com/{full_name}",
                description=(item.get("description") or "").strip(),
                language=(item.get("language") or "").strip(),
                stars=stars,
                forks=int(item.get("forks_count") or 0),
                stars_period=stars,  # 新建仓库的总 Star 即为窗口期内新增 Star
                period_label=f"新建 {period_label}",
                topics=list(item.get("topics") or []),
                created_at=created_date,
                sources=["search"],
            )
            if full_name not in seen:
                seen[full_name] = repo

        # 轻微间隔，友好对待 API 速率限制
        if idx < len(queries):
            time.sleep(0.6)

    logger.info(
        "GitHub Search API (近 %d 天, >=%d★) 抓取到 %d 个候选仓库",
        since_days,
        min_stars,
        len(seen),
    )
    return list(seen.values())


def enrich_repo_metadata(session: requests.Session, repos: List[RepoItem]) -> None:
    """对缺少 topics 或 created_at 的入选仓库（主要来自 Trending）补充元数据"""
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    for repo in repos:
        if repo.topics and repo.created_at:
            continue
        api_url = f"https://api.github.com/repos/{repo.full_name}"
        try:
            resp = session.get(api_url, headers=headers, timeout=REQUEST_TIMEOUT)
            if resp.status_code == 403:
                logger.warning("补充仓库元数据时触发 GitHub API 限流，停止后续补充")
                break
            if resp.status_code != 200:
                continue
            data = resp.json()
            if not repo.topics:
                repo.topics = list(data.get("topics") or [])
            if not repo.created_at and data.get("created_at"):
                repo.created_at = str(data["created_at"])[:10]
            if not repo.description and data.get("description"):
                repo.description = str(data["description"]).strip()
            if not repo.language and data.get("language"):
                repo.language = str(data["language"]).strip()
            if not repo.stars and data.get("stargazers_count"):
                repo.stars = int(data["stargazers_count"])
        except Exception as exc:
            logger.debug("补充仓库 %s 元数据失败: %s", repo.full_name, exc)


def fetch_readme_excerpt(session: requests.Session, full_name: str, max_chars: int = 1600) -> str:
    """获取仓库 README 纯文本前段，供 LLM 生成更准确的中文亮点摘要"""
    api_url = f"https://api.github.com/repos/{full_name}/readme"
    headers = {
        "Accept": "application/vnd.github.raw+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    try:
        resp = session.get(api_url, headers=headers, timeout=REQUEST_TIMEOUT)
        if resp.status_code != 200:
            return ""
        raw = resp.text
        # 清理 HTML 标签、图片徽章与多余空行
        cleaned = re.sub(r"<[^>]+>", " ", raw)
        cleaned = re.sub(r"!\[[^\]]*\]\([^)]+\)", " ", cleaned)
        cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
        cleaned = re.sub(r"```[\s\S]*?```", " ", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        return cleaned[:max_chars]
    except Exception:
        return ""


# ==============================================================================
# 双源合并、过滤与综合排序
# ==============================================================================


def merge_and_rank_repos(
    trending_repos: List[RepoItem],
    search_repos: List[RepoItem],
    top_n: int,
    window_days: int,
    now_bj: datetime,
    prefer_new_weight: float = 1.0,
    exclude_repos: Optional[Set[str]] = None,
) -> List[RepoItem]:
    """
    单板块内合并双源数据、执行 AI 相关性 + 降噪过滤，并按综合热度排序取 Top N。
    若传入 exclude_repos（小写 full_name 集合），会直接忽略已推送的仓库并顺延补齐。
    """
    excluded = exclude_repos or set()
    merged: Dict[str, RepoItem] = {}

    for repo in trending_repos:
        merged[repo.full_name.lower()] = repo

    for repo in search_repos:
        key = repo.full_name.lower()
        if key in merged:
            existing = merged[key]
            if "search" not in existing.sources:
                existing.sources.append("search")
            if not existing.topics and repo.topics:
                existing.topics = repo.topics
            if not existing.created_at and repo.created_at:
                existing.created_at = repo.created_at
            if not existing.description and repo.description:
                existing.description = repo.description
            if repo.stars > existing.stars:
                existing.stars = repo.stars
        else:
            merged[key] = repo

    filtered: List[RepoItem] = []
    for key, repo in merged.items():
        if key in excluded:
            continue
        if not is_ai_repo(repo):
            continue
        if is_noise_repo(repo):
            continue

        # 综合打分：近期增速/爆发力 + 总 Star 底座 + 双源命中奖励 + 工程语言加成
        score = 0.0
        has_trending = "trending" in repo.sources
        has_search = "search" in repo.sources

        if has_trending:
            score += math.log1p(max(repo.stars_period, 1)) * 28.0
            score += math.log1p(max(repo.stars, 1)) * 9.0

        if has_search:
            age_days = float(window_days)
            if repo.created_at:
                try:
                    created_dt = datetime.strptime(repo.created_at, "%Y-%m-%d").replace(tzinfo=BEIJING_TZ)
                    age_days = max((now_bj - created_dt).total_seconds() / 86400.0, 0.5)
                except ValueError:
                    pass
            stars_per_day = repo.stars / max(age_days, 0.5)
            search_score = (
                math.log1p(stars_per_day) * 26.0 + math.log1p(max(repo.stars, 1)) * 11.0
            ) * prefer_new_weight
            score = max(score, search_score)

        if has_trending and has_search:
            score += 24.0

        if repo.language in CODE_LANGUAGES:
            score += 6.0

        repo.score = round(score, 2)
        repo.category = infer_category(repo)
        filtered.append(repo)

    filtered.sort(key=lambda r: (r.score, r.stars_period, r.stars), reverse=True)
    return filtered[:top_n]


def build_report_sections(
    session: requests.Session,
    mode: str,
    now_bj: datetime,
    sent_history: Optional[Set[str]] = None,
) -> Tuple[str, str, List[ReportSection]]:
    """
    根据模式构建报告标题与各板块内容：
    - daily:   昨天 Top 5 + 前三天 Top 5（忽略本周已推送项目，两栏间也不重复，共 10 条）
    - weekly:  过去一周 Top 10（不受去重过滤）
    - monthly: 过去一个月 Top 10（不受去重过滤）
    """
    date_str = now_bj.strftime("%Y-%m-%d")

    if mode == "monthly":
        trending_monthly = fetch_github_trending(session, "monthly", "本月飙升")
        search_monthly = fetch_github_search_ai(
            session, since_days=30, min_stars=120, period_label="近30天", now_bj=now_bj
        )
        items = merge_and_rank_repos(
            trending_monthly, search_monthly, top_n=10, window_days=30, now_bj=now_bj
        )
        sections = [
            ReportSection(
                key="monthly",
                title="过去一个月热门 AI 项目",
                subtitle="每月 1 号固定推送 · 近 30 天 Trending 飙升榜 × 新锐高 Star 综合 Top 10",
                badge_text="月度 Top 10",
                items=items,
            )
        ]
        subject = f"🌙 GitHub AI 热门月报 · 过去一月 Top 10（{date_str}）"
        headline = "GitHub AI 热门月报"
        return subject, headline, sections

    if mode == "weekly":
        trending_weekly = fetch_github_trending(session, "weekly", "本周飙升")
        search_weekly = fetch_github_search_ai(
            session, since_days=7, min_stars=40, period_label="近7天", now_bj=now_bj
        )
        items = merge_and_rank_repos(
            trending_weekly, search_weekly, top_n=10, window_days=7, now_bj=now_bj
        )
        sections = [
            ReportSection(
                key="weekly",
                title="过去一周热门 AI 项目",
                subtitle="每周一固定推送 · 近 7 天 Trending 飙升榜 × 新锐高 Star 综合 Top 10",
                badge_text="周度 Top 10",
                items=items,
            )
        ]
        subject = f"📅 GitHub AI 热门周报 · 过去一周 Top 10（{date_str}）"
        headline = "GitHub AI 热门周报"
        return subject, headline, sections

    # 默认 daily 模式：昨天 Top 5 + 前三天 Top 5（忽略本周已推项目，两栏之间也不重复，共 10 条）
    excluded = set(sent_history or set())
    trending_daily = fetch_github_trending(session, "daily", "昨日飙升")
    search_yesterday = fetch_github_search_ai(
        session, since_days=2, min_stars=10, period_label="近1日", now_bj=now_bj, per_query=40
    )
    search_3days = fetch_github_search_ai(
        session, since_days=3, min_stars=15, period_label="近3天", now_bj=now_bj, per_query=40
    )

    trending_for_yesterday = [
        RepoItem(**{**r.__dict__, "sources": list(r.sources), "topics": list(r.topics)})
        for r in trending_daily
    ]
    trending_for_3days = [
        RepoItem(**{**r.__dict__, "sources": list(r.sources), "topics": list(r.topics)})
        for r in trending_daily
    ]

    yesterday_items = merge_and_rank_repos(
        trending_for_yesterday,
        search_yesterday,
        top_n=5,
        window_days=1,
        now_bj=now_bj,
        prefer_new_weight=0.95,
        exclude_repos=excluded,
    )

    # 将刚入选「昨天 Top 5」的项目也加入排除集，避免同一封日报内重复
    excluded_for_3days = excluded | {r.full_name.lower() for r in yesterday_items}
    three_days_items = merge_and_rank_repos(
        trending_for_3days,
        search_3days,
        top_n=5,
        window_days=3,
        now_bj=now_bj,
        prefer_new_weight=1.18,
        exclude_repos=excluded_for_3days,
    )

    sections = [
        ReportSection(
            key="yesterday",
            title="🔥 昨天热门 AI 项目",
            subtitle="GitHub 今日飙升榜 × 近 24h 新锐 AI 项目 · Top 5（已自动去重）",
            badge_text="昨天 Top 5",
            items=yesterday_items,
        ),
        ReportSection(
            key="three_days",
            title="🚀 前三天热门 AI 项目",
            subtitle="近 3 天新开源高增长 AI 项目 × 飙升趋势 · Top 5（已自动去重）",
            badge_text="前三天 Top 5",
            items=three_days_items,
        ),
    ]
    subject = f"🤖 GitHub AI 热门日报 · 昨天+前三天 Top 10（{date_str}）"
    headline = "GitHub AI 热门日报"
    return subject, headline, sections


# ==============================================================================
# 可选 LLM 中文亮点解读（支持 OpenAI 兼容接口，未配置自动零成本降级）
# ==============================================================================


def enrich_with_llm(
    session: requests.Session,
    sections: List[ReportSection],
    api_key: str,
    base_url: str,
    model: str,
) -> bool:
    """
    为最终入选的项目生成简洁中文亮点解读。
    若在 daily 模式中某仓库同时出现在「昨天」与「前三天」，仅调用一次 LLM 并复用结果。
    """
    if not api_key:
        logger.info("未配置 LLM_API_KEY，跳过大模型中文解读（零成本降级模式）")
        return False

    endpoint = base_url.rstrip("/") + "/chat/completions"
    llm_session = build_session()
    cache: Dict[str, Tuple[str, str]] = {}
    success_count = 0

    all_repos: List[RepoItem] = [repo for sec in sections for repo in sec.items]
    logger.info("已启用 LLM 中文解读（模型: %s），开始处理 %d 条项目...", model, len(all_repos))

    for repo in all_repos:
        key = repo.full_name.lower()
        if key in cache:
            repo.llm_summary, repo.category = cache[key]
            continue

        readme_excerpt = fetch_readme_excerpt(session, repo.full_name)
        prompt = (
            "你是一位资深 AI 开源技术编辑。请根据以下 GitHub 仓库信息，输出严格 JSON 格式：\n"
            '{"category": "2-5字中文分类标签", "summary": "2句精炼中文解读（70-120字）：第一句说明核心功能，第二句点出技术亮点或适用场景，不要空话套话"}\n\n'
            f"仓库名: {repo.full_name}\n"
            f"编程语言: {repo.language or '未知'}\n"
            f"Star 数: {repo.stars}\n"
            f"Topics: {', '.join(repo.topics[:8]) or '无'}\n"
            f"原简介: {repo.description or '无'}\n"
            f"README 节选: {readme_excerpt or '无'}"
        )

        try:
            resp = llm_session.post(
                endpoint,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model,
                    "temperature": 0.3,
                    "max_tokens": 500,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": "只返回合法 JSON，不要包含 Markdown 代码块标记。"},
                        {"role": "user", "content": prompt},
                    ],
                },
                timeout=30,
            )
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"].strip()
            content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content, flags=re.I).strip()
            parsed = json.loads(content)
            summary = str(parsed.get("summary") or "").strip()
            category = str(parsed.get("category") or repo.category).strip()[:12]
            if summary:
                repo.llm_summary = summary
                repo.category = category or repo.category
                cache[key] = (repo.llm_summary, repo.category)
                success_count += 1
        except Exception as exc:
            logger.warning("LLM 解读仓库 %s 失败（已自动降级）: %s", repo.full_name, exc)

    logger.info("LLM 中文解读完成，成功 %d 个独立仓库", success_count)
    return success_count > 0


# ==============================================================================
# 响应式 HTML 邮件渲染
# ==============================================================================


def render_source_badge(sources: List[str]) -> str:
    if "trending" in sources and "search" in sources:
        return (
            '<span style="display:inline-block;padding:2px 8px;border-radius:999px;'
            'font-size:11px;font-weight:600;background:#FEF3C7;color:#B45309;">双榜命中</span>'
        )
    if "trending" in sources:
        return (
            '<span style="display:inline-block;padding:2px 8px;border-radius:999px;'
            'font-size:11px;font-weight:600;background:#FEE2E2;color:#B91C1C;">Trending 飙升</span>'
        )
    return (
        '<span style="display:inline-block;padding:2px 8px;border-radius:999px;'
        'font-size:11px;font-weight:600;background:#DBEAFE;color:#1D4ED8;">近期新秀</span>'
    )


def render_repo_card(index: int, repo: RepoItem) -> str:
    full_name_esc = html.escape(repo.full_name)
    url_esc = html.escape(repo.url)
    cat_esc = html.escape(repo.category)
    source_badge = render_source_badge(repo.sources)

    rank_bg = "#111827" if index <= 3 else "#4B5563"
    if index == 1:
        rank_bg = "#DC2626"
    elif index == 2:
        rank_bg = "#EA580C"
    elif index == 3:
        rank_bg = "#D97706"

    # 简介区块（优先 LLM 中文解读，否则原简介）
    if repo.llm_summary:
        desc_html = (
            '<div style="margin-top:10px;padding:10px 12px;background:#F8FAFC;'
            'border-left:3px solid #2563EB;border-radius:6px;font-size:14px;'
            'line-height:1.65;color:#1F2937;">'
            '<span style="display:inline-block;margin-right:6px;padding:1px 6px;'
            'border-radius:4px;background:#DBEAFE;color:#1D4ED8;font-size:11px;font-weight:600;">AI 解读</span>'
            f"{html.escape(repo.llm_summary)}"
            "</div>"
        )
    else:
        raw_desc = repo.description or "暂无项目简介，点击标题查看 GitHub 仓库详情。"
        desc_html = (
            '<div style="margin-top:10px;font-size:14px;line-height:1.6;color:#374151;">'
            f"{html.escape(raw_desc)}"
            "</div>"
        )

    # 数据指标条
    metrics: List[str] = [f"⭐ <strong>{format_number(repo.stars)}</strong>"]
    if repo.stars_period > 0 and repo.period_label:
        metrics.append(
            f'<span style="color:#059669;font-weight:600;">📈 +{format_number(repo.stars_period)} ({html.escape(repo.period_label)})</span>'
        )
    if repo.language:
        metrics.append(f"💻 {html.escape(repo.language)}")
    if repo.created_at:
        metrics.append(f"📅 {html.escape(repo.created_at)}")

    metrics_html = ' &nbsp;·&nbsp; '.join(metrics)

    # Topics 标签（最多显示 4 个）
    topics_html = ""
    if repo.topics:
        pills = "".join(
            '<span style="display:inline-block;margin:4px 6px 0 0;padding:2px 8px;'
            'border-radius:999px;background:#F3F4F6;color:#4B5563;font-size:11px;">'
            f"#{html.escape(t)}"
            "</span>"
            for t in repo.topics[:4]
        )
        topics_html = f'<div style="margin-top:8px;">{pills}</div>'

    return f"""
    <table width="100%" cellpadding="0" cellspacing="0" border="0" style="margin-bottom:14px;background:#FFFFFF;border:1px solid #E5E7EB;border-radius:12px;">
      <tr>
        <td style="padding:16px 18px;">
          <table width="100%" cellpadding="0" cellspacing="0" border="0">
            <tr>
              <td valign="middle">
                <span style="display:inline-block;width:24px;height:24px;line-height:24px;text-align:center;border-radius:6px;background:{rank_bg};color:#FFFFFF;font-size:12px;font-weight:700;margin-right:8px;vertical-align:middle;">{index}</span>
                <a href="{url_esc}" target="_blank" style="color:#111827;font-size:16px;font-weight:700;text-decoration:none;vertical-align:middle;word-break:break-all;">{full_name_esc}</a>
              </td>
            </tr>
            <tr>
              <td style="padding-top:8px;">
                <span style="display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600;background:#EEF2FF;color:#4338CA;margin-right:6px;">{cat_esc}</span>
                {source_badge}
              </td>
            </tr>
          </table>
          {desc_html}
          <div style="margin-top:11px;font-size:12px;color:#6B7280;line-height:1.6;">
            {metrics_html}
          </div>
          {topics_html}
        </td>
      </tr>
    </table>
    """


def render_email_html(
    headline: str,
    mode: str,
    sections: List[ReportSection],
    now_bj: datetime,
    llm_enabled: bool,
) -> str:
    date_display = now_bj.strftime("%Y年%m月%d日")
    weekday_cn = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"][now_bj.weekday()]
    total_count = sum(len(sec.items) for sec in sections)

    mode_desc_map = {
        "daily": "每日推送 · 昨天 Top 5 + 前三天 Top 5（本周自动去重，每周一清空）",
        "weekly": "每周一固定推送 · 过去一周 Top 10",
        "monthly": "每月 1 号固定推送 · 过去一个月 Top 10",
    }
    mode_desc = mode_desc_map.get(mode, "GitHub AI 热门精选")

    sections_html_parts: List[str] = []
    for sec in sections:
        if sec.items:
            cards_html = "".join(
                render_repo_card(idx, repo) for idx, repo in enumerate(sec.items, start=1)
            )
        else:
            cards_html = (
                '<div style="padding:20px;background:#FFFFFF;border:1px dashed #D1D5DB;'
                'border-radius:10px;text-align:center;color:#6B7280;font-size:14px;">'
                "本时间窗口暂未抓取到符合条件的 AI 工程项目，请稍后重试或检查网络/GITHUB_TOKEN 配置。"
                "</div>"
            )

        sections_html_parts.append(
            f"""
            <div style="margin-top:24px;">
              <table width="100%" cellpadding="0" cellspacing="0" border="0" style="margin-bottom:12px;">
                <tr>
                  <td>
                    <div style="font-size:18px;font-weight:700;color:#111827;">{html.escape(sec.title)}</div>
                    <div style="margin-top:3px;font-size:12px;color:#6B7280;">{html.escape(sec.subtitle)}</div>
                  </td>
                  <td align="right" valign="top" style="white-space:nowrap;">
                    <span style="display:inline-block;padding:4px 10px;border-radius:999px;background:#111827;color:#FFFFFF;font-size:11px;font-weight:600;">{html.escape(sec.badge_text)}</span>
                  </td>
                </tr>
              </table>
              {cards_html}
            </div>
            """
        )

    sections_html = "".join(sections_html_parts)
    llm_note = "已启用 AI 中文亮点解读" if llm_enabled else "零成本原简介模式（可配置 LLM_API_KEY 开启中文解读）"

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{html.escape(headline)}</title>
</head>
<body style="margin:0;padding:0;background-color:#F3F4F6;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Hiragino Sans GB','Microsoft YaHei',sans-serif;">
  <table width="100%" cellpadding="0" cellspacing="0" border="0" style="background-color:#F3F4F6;padding:20px 10px;">
    <tr>
      <td align="center">
        <table width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:680px;">
          <!-- Header Banner -->
          <tr>
            <td style="background:linear-gradient(135deg,#0F172A 0%,#1E3A8A 100%);border-radius:16px;padding:26px 24px;color:#FFFFFF;">
              <div style="font-size:12px;letter-spacing:1px;text-transform:uppercase;color:#93C5FD;font-weight:600;">
                GITHUB AI RADAR · {date_display} {weekday_cn}
              </div>
              <div style="margin-top:8px;font-size:24px;font-weight:800;line-height:1.3;color:#FFFFFF;">
                {html.escape(headline)}
              </div>
              <div style="margin-top:8px;font-size:13px;color:#DBEAFE;line-height:1.6;">
                {html.escape(mode_desc)} · 本期共精选 <strong>{total_count}</strong> 个工程实战项目
              </div>
            </td>
          </tr>

          <!-- Sections -->
          <tr>
            <td>
              {sections_html}
            </td>
          </tr>

          <!-- Footer -->
          <tr>
            <td style="padding:24px 12px 8px 12px;text-align:center;font-size:12px;color:#9CA3AF;line-height:1.7;">
              <div>数据来源：GitHub Trending × GitHub Search API（已过滤 awesome 清单与纯教程仓库）</div>
              <div>{html.escape(llm_note)} · 自动调度规则：每月 1 号发月报 / 每周一发周报 / 其余日期发日报</div>
              <div style="margin-top:4px;">由 GitHub AI Radar 自动生成并推送</div>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>
"""


# ==============================================================================
# 邮件发送
# ==============================================================================


def _build_smtp_ssl_context() -> ssl.SSLContext:
    """创建兼容 OpenSSL 3.x 与国内邮件服务器（如 QQ 邮箱）的 SSLContext"""
    ctx = ssl.create_default_context()
    # Python 3.11 + OpenSSL 3.x 连接 smtp.qq.com 时常见 UNEXPECTED_EOF_WHILE_READING
    if hasattr(ssl, "OP_IGNORE_UNEXPECTED_EOF"):
        ctx.options |= ssl.OP_IGNORE_UNEXPECTED_EOF
    return ctx


def send_email(
    subject: str,
    html_content: str,
    sender_email: str,
    sender_auth_code: str,
    receiver_emails: List[str],
    smtp_host: str,
    smtp_port: int,
) -> None:
    if not sender_email or not sender_auth_code or not receiver_emails:
        raise ValueError(
            "缺少邮件配置：请设置 SENDER_EMAIL、SENDER_AUTH_CODE 和 RECEIVER_EMAIL 环境变量"
        )

    msg = MIMEMultipart("alternative")
    msg["From"] = formataddr((str(Header("GitHub AI Radar", "utf-8")), sender_email))
    msg["To"] = ", ".join(receiver_emails)
    msg["Subject"] = Header(subject, "utf-8")
    msg.attach(MIMEText(html_content, "html", "utf-8"))

    # 构建发信尝试列表：默认配置先试 2 次；若为 smtp.qq.com:465，自动降级尝试 587 (STARTTLS)
    attempts: List[Tuple[int, bool]] = [
        (smtp_port, smtp_port == 465),
        (smtp_port, smtp_port == 465),
    ]
    if smtp_host.lower() == "smtp.qq.com" and smtp_port == 465:
        attempts.extend([(587, False), (587, False)])
    else:
        attempts.append((smtp_port, smtp_port == 465))

    ssl_ctx = _build_smtp_ssl_context()
    last_error: Optional[Exception] = None

    for idx, (port, use_ssl) in enumerate(attempts, start=1):
        mode_name = "SSL" if use_ssl else "STARTTLS"
        logger.info(
            "正在通过 %s:%d (%s) 发送邮件给 %s（第 %d/%d 次尝试）...",
            smtp_host,
            port,
            mode_name,
            ", ".join(receiver_emails),
            idx,
            len(attempts),
        )
        server: Optional[smtplib.SMTP] = None
        try:
            if use_ssl:
                server = smtplib.SMTP_SSL(smtp_host, port, timeout=30, context=ssl_ctx)
            else:
                server = smtplib.SMTP(smtp_host, port, timeout=30)
                server.ehlo()
                server.starttls(context=ssl_ctx)
                server.ehlo()

            server.login(sender_email, sender_auth_code)
            server.sendmail(sender_email, receiver_emails, msg.as_string())
            try:
                server.quit()
            except Exception:
                pass
            logger.info("邮件发送成功！")
            return
        except smtplib.SMTPAuthenticationError:
            # 账号或授权码错误，直接抛出，不再无意义重试
            raise
        except (ssl.SSLError, OSError, smtplib.SMTPException) as exc:
            last_error = exc
            logger.warning(
                "通过 %s:%d (%s) 发信失败（第 %d/%d 次）: %s",
                smtp_host,
                port,
                mode_name,
                idx,
                len(attempts),
                exc,
            )
            if server is not None:
                try:
                    server.close()
                except Exception:
                    pass
            if idx < len(attempts):
                wait_sec = 3 * idx
                logger.info("等待 %d 秒后重试...", wait_sec)
                time.sleep(wait_sec)

    raise RuntimeError(f"邮件发送失败（已重试 {len(attempts)} 次）: {last_error}") from last_error


# ==============================================================================
# 主流程入口
# ==============================================================================


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="GitHub AI Radar — 定时拉取 GitHub 热门 AI 项目")
    parser.add_argument(
        "--mode",
        choices=["auto", "daily", "weekly", "monthly"],
        default=None,
        help="推送模式：auto（默认按北京时间日历判断）| daily | weekly | monthly",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅抓取并生成本地预览 HTML，不发送邮件",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="dry-run 模式下的 HTML 输出文件路径（默认 preview.html）",
    )
    return parser.parse_args()


def main() -> int:
    load_dotenv(Path(__file__).resolve().parent / ".env")
    args = parse_args()

    now_bj = get_beijing_now()
    mode_setting = args.mode or os.getenv("REPORT_MODE", "auto")
    mode = resolve_report_mode(mode_setting, now_bj)
    dry_run = args.dry_run or os.getenv("DRY_RUN", "false").strip().lower() == "true"

    logger.info(
        "启动 GitHub AI Radar | 北京时间: %s | 决策模式: %s (配置=%s) | DRY_RUN=%s",
        now_bj.strftime("%Y-%m-%d %H:%M:%S"),
        mode,
        mode_setting,
        dry_run,
    )

    github_token = os.getenv("GITHUB_TOKEN", "").strip()
    session = build_session(github_token)

    sent_history = load_weekly_sent_history(now_bj) if mode == "daily" else set()
    subject, headline, sections = build_report_sections(
        session, mode, now_bj, sent_history=sent_history
    )

    # 补充最终入选项目的 topics 与创建时间（用于展示与分类）
    final_repos = [repo for sec in sections for repo in sec.items]
    enrich_repo_metadata(session, final_repos)
    for repo in final_repos:
        repo.category = infer_category(repo)

    # 可选：LLM 中文亮点解读
    llm_enabled = enrich_with_llm(
        session=session,
        sections=sections,
        api_key=os.getenv("LLM_API_KEY", "").strip(),
        base_url=os.getenv("LLM_BASE_URL", "https://api.deepseek.com/v1").strip(),
        model=os.getenv("LLM_MODEL", "deepseek-chat").strip(),
    )

    html_content = render_email_html(
        headline=headline,
        mode=mode,
        sections=sections,
        now_bj=now_bj,
        llm_enabled=llm_enabled,
    )

    # 打印本期精选摘要到终端日志
    for sec in sections:
        logger.info("====== %s (%d 条) ======", sec.title, len(sec.items))
        for idx, repo in enumerate(sec.items, start=1):
            logger.info(
                "  #%d %s | ★%d (+%d) | %s | %s",
                idx,
                repo.full_name,
                repo.stars,
                repo.stars_period,
                repo.language or "-",
                "/".join(repo.sources),
            )

    if dry_run:
        output_name = args.output or (f"preview_{mode}.html" if args.mode else "preview.html")
        output_path = Path(output_name).resolve()
        output_path.write_text(html_content, encoding="utf-8")
        logger.info("DRY_RUN 模式完成，已生成本地预览文件: %s", output_path)
        return 0

    sender_email = os.getenv("SENDER_EMAIL", "").strip()
    sender_auth_code = os.getenv("SENDER_AUTH_CODE", "").strip()
    receiver_raw = os.getenv("RECEIVER_EMAIL", "").strip()
    receiver_emails = [e.strip() for e in receiver_raw.split(",") if e.strip()]
    smtp_host = os.getenv("SMTP_HOST", "smtp.qq.com").strip() or "smtp.qq.com"
    smtp_port = int(os.getenv("SMTP_PORT", "465").strip() or "465")

    send_email(
        subject=subject,
        html_content=html_content,
        sender_email=sender_email,
        sender_auth_code=sender_auth_code,
        receiver_emails=receiver_emails,
        smtp_host=smtp_host,
        smtp_port=smtp_port,
    )

    # 更新本周去重历史：每周一清空一次；日报发信成功后追加写入本周已推仓库
    if now_bj.weekday() == 0:
        save_weekly_sent_history(now_bj, set(), clear=True)
    elif mode == "daily":
        updated_history = set(sent_history) | {r.full_name.lower() for r in final_repos}
        save_weekly_sent_history(now_bj, updated_history, clear=False)

    return 0


if __name__ == "__main__":
    sys.exit(main())
