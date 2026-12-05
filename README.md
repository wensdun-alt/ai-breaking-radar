# 🚨 AI Breaking Radar & Content Studio

> 零服务器、全天候运行的 **AI 前沿炸裂情报实时雷达 & 多平台创作者内容引擎**。  
> 基于 Python 3.12 + SQLite（Git `data` 分支持久化）+ GitHub Actions + 飞书交互式卡片，在 2,000 分钟/月免费额度内实现 24/7 自动化采集、逐字引证防幻觉核验、幂等防重复推送与爆款话术赋能。

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![GitHub Actions](https://img.shields.io/badge/Serverless-GitHub%20Actions-2088FF?logo=githubactions&logoColor=white)
![SQLite](https://img.shields.io/badge/State-SQLite%20via%20Git-003B57?logo=sqlite&logoColor=white)
![Tests](https://img.shields.io/badge/Tests-38%20Passing-2ea44f)

---

## 核心架构

```mermaid
flowchart TD
    A["15+ 全球 AI 一手源<br/>(RSS / HF Daily Papers / Hacker News)"] --> B["合规抓取层 network.py<br/>(SSRF 防护 · robots.txt · 限速 · 正文提取)"]
    B --> C["SQLite 45天指纹 & 事件去重<br/>(无新文章 = 0 LLM 调用)"]
    C --> D{"运行模式"}
    D -->|"实时雷达 watch (每30分钟)"| E["高门槛炸裂评级 breaking.py<br/>(4/5分严选 · 逐字引证硬校验)"]
    D -->|"每日早报 run (可选)"| F["严肃事实底座 analyze.py<br/>→ 爆款改写 studio.py"]
    G["推特爆款话术库 style_bank.json<br/>(支持 style-ingest 自动拆解沉淀)"] --> E
    G --> F
    E --> H["飞书实时红/橙卡片 notify.py<br/>(HMAC-SHA256 签名 · 小红书/X 切入参考)"]
    F --> I["HTML/Markdown 归档 + QQ/飞书双投递"]
    H --> J["两阶段幂等状态机<br/>sending → sent / failed / uncertain"]
    I --> J
    J --> K["私有 data 分支持久化 SQLite"]
```

---

## 核心工程亮点

1. **对 LLM 零信任的防幻觉硬护栏**
   - 标题、原文链接、发布时间 100% 由程序从原始抓取数据绑定，**禁止模型生成或篡改 URL**（正则扫描正文，出现未授权链接直接打回重试）。
   - **逐字引证校验（Verbatim Evidence Check）**：模型输出的 `evidence_quote` 及旧事件更新的 `new_development` 必须是原文证据中的精确子串。
   - Pydantic 强校验中文字数、结构完整性、历史 `event_key` 跨媒体去重与归因要求。

2. **安全合规抓取引擎（`ai_digest/network.py`）**
   - 内置 SSRF 防护（严格拦截 `127.0.0.1`、局域网、云元数据 IP 及非标准端口）；
   - 全链路遵守 `robots.txt`（含 HTTP 重定向后的目标域名复检）；
   - 单域名最小请求间隔限速 + 3MB 响应体上限 + 指数退避重试。

3. **无服务器分布式状态机与防重复轰炸**
   - 利用私有 Git `data` 分支持久化 `history.sqlite`（含 `articles`、`seen_candidates`、`breaking_alerts`、`reports`、`deliveries` 表），零数据库运维费用。
   - **无新文章零消耗**：高频轮询先查 `seen_candidates`，未发现新内容直接安静退出（0 LLM Token 消耗）。
   - **发送前置落盘（Two-phase Checkpoint）**：发送前先标记 `sending` 并推送状态；若网络断开导致状态不明，标记 `uncertain` 并**阻断盲目自动重发**，避免消息轰炸。
   - 并发锁互斥（`concurrency: ai-digest-production`）+ 独立看门狗工作流（`watchdog.yml`）防范云端定时任务漏跑。

4. **创作者工作流闭环（事实底座 × 爆款话术库）**
   - 实时雷达按 **5 分核弹级（红卡） / 4 分重磅级（橙卡）** 极严筛选，宁缺毋滥，自动推送到飞书群，并附带 **小红书封面大字 + 切入钩子** 与 **X / Twitter 强钩子角度**。
   - 内置半自动爆款话术拆解器（`python -m ai_digest style-ingest`），可将收藏的高赞推文样本抽象为结构化模板沉淀至 `config/style_bank.json`。

---

## 目录结构

| 路径 | 说明 |
| :--- | :--- |
| `ai_digest/collect.py` | 多源采集引擎（RSS / Atom / Hugging Face Daily Papers / Hacker News Algolia / GitHub API），支持热度过滤与跨源轮询均衡 |
| `ai_digest/network.py` | 合规 HTTP 抓取器（SSRF 防护、`robots.txt` 校验、规范化 URL、内容指纹） |
| `ai_digest/breaking.py` | 高门槛实时炸裂情报引擎（4/5 分严选 + 逐字引证 + 爆款话术注入） |
| `ai_digest/analyze.py` | 每日严肃事实底座分析与校验 |
| `ai_digest/studio.py` | 多平台账号矩阵内容改写引擎（含防编造 URL 校验） |
| `ai_digest/style.py` | 推特爆款话术库加载、动态轮换与 LLM 自动提炼入库 |
| `ai_digest/notify.py` | 飞书自定义机器人交互式卡片推送（支持 HMAC-SHA256 签名、超长自动拆卡、逐条幂等防重） |
| `ai_digest/store.py` & `state.py` | SQLite 状态存储与 Git `data` 分支同步 |
| `config/` | `sources.json`（信息源）、`style_bank.json`（爆款话术库）、`accounts.json`（平台账号配置） |
| `.github/workflows/` | `breaking.yml`（每 30 分钟实时雷达）、`daily.yml`（定时日报）、`watchdog.yml`（漏跑自愈）、`test.yml`（离线 CI） |
| `tests/` | 38 项离线单元测试（含 MockTransport、防注入、幂等投递、Git 往返） |

---

## 快速本地体验（无需任何 API Key）

```bash
python -m venv .venv
# Windows: .\.venv\Scripts\python.exe -m pip install -r requirements.lock && .\.venv\Scripts\python.exe -m pip install --no-deps -e .
# macOS/Linux:
pip install -r requirements.lock
pip install --no-deps -e .

# 1. 运行全部 38 项离线单元测试
pytest -q

# 2. 生成完全离线演示预览（不调用 API、不发消息）
python -m ai_digest run --demo --date 2026-10-26
```

## 配置真实运行与云端部署

1. 复制 `.env.example` 为 `.env`，填入兼容 OpenAI Chat Completions 协议的模型密钥（默认 DeepSeek）及飞书自定义机器人 `FEISHU_WEBHOOK_URL` / `FEISHU_WEBHOOK_SECRET`。
2. 验证飞书连通性与信息源：
   ```bash
   python -m ai_digest feishu-check --send-test
   python -m ai_digest check-sources --feed-only
   ```
3. 本地实时守护或云端运行：
   ```bash
   # 本地每 10 分钟巡检一次，发现 4/5 分炸裂消息立刻推飞书
   python -m ai_digest watch --send --interval 10 --min-score 4
   ```
4. **安全建议**：若部署为个人云端定时任务，请使用 **Private 仓库** 运行并保存 `data` 分支历史状态，公开展示仓仅存放脱敏源码。

---

## License

MIT
