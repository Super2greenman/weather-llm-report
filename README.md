# 天气采集与大模型日报系统

多城市七天预报采集 → pandas 校验隔离 → 去重入库 → 大模型生成日报，带 Web 前端与定时任务。
支持**任意城市搜索**与**大模型出行助手对话**。
默认零配置可跑：SQLite 文件库 + 规则模板日报；配好 MySQL / LLM API Key 后自动升级。

## 功能一览

| 模块 | 说明 |
| --- | --- |
| 数据采集 | requests + BeautifulSoup 解析中国天气网七天预报页，默认 8 个城市串行抓取；处理编码差异（apparent_encoding → utf-8 → gb18030 逐级回落）与页面结构变动（多套选择器 → 图标编号兜底 → JSON 备用源） |
| 城市搜索 | 任意城市名走天气网城市搜索接口（JSONP 片段解析 + 9 位编码过滤 + 名称排序），带内存与数据库双层缓存；选中后**按需采集**入库，不进默认监控列表 |
| 实时补充 | 抓取 `d1.weather.com.cn` 实时观测，为今日记录补上湿度、AQI、实况温度、降水量 |
| 数据校验 | pandas 检查缺失值、温度越界、高低温倒挂、湿度越界、昼夜温差，异常记录 `status=isolated` 隔离，不进入日报 |
| 去重入库 | `UNIQUE(city_code, obs_date)`，重复采集只更新不新增；返回新增/更新条数 |
| 断点续跑 | 每采集完一个城市就落一次 `data/checkpoint.json`，失败城市保留在断点里，下次自动跳过已完成城市 |
| 失败重试 | 单请求 3 次重试 + 指数退避；直连失败自动回落系统代理 |
| 大模型日报 | 结构化天气 + 趋势指标拼装 Prompt → OpenAI 兼容接口 → Markdown 落盘 `reports/YYYY-MM-DD.md`；无 Key 时用规则模板兜底 |
| AI 出行助手 | 把七天预报 + 实况 + 趋势压成上下文，SSE 流式对话（逐字返回），支持多轮；对话记录落库可回放；**无 Key 时用规则意图引擎兜底**（识别带伞 / 穿衣 / 出行 / 风力 / 空气 / 日期指代） |
| 定时任务 | 每日 `COLLECT_AT` 采集、`REPORT_AT` 生成日报（线程实现，无额外依赖） |
| Web 前端 | 城市搜索联想、城市七天详情卡、城市卡片、七天温度趋势图（原生 SVG）、数据明细表、采集日志、日报阅读器、对话面板、CSV 导出 |

> 不想先跑一遍？`docs/samples/` 下有两份真实生成的日报样例，可以直接看输出效果。

## 快速开始

### 方式一：一键启动（推荐）

Windows 双击 `run.bat`，macOS / Linux 执行 `./run.sh`。
脚本会自动在机器上找到「已装好依赖」的 Python 解释器、初始化数据库，然后启动服务；依赖缺失时会直接提示安装命令。

> 本机可能有多个 Python（Anaconda、Python.org、WindowsApps 等），PATH 里排第一的往往没装 Flask / pandas，
> 所以不要直接 `python server.py`，用启动脚本更稳。

### 方式二：手动命令

```bash
cd weather-daily-system
pip install -r requirements.txt

# 1) 建库 + 跑一次真实采集 + 生成日报
python cli.py init
python cli.py collect
python cli.py report

# 2) 启动 Web 服务
python server.py          # 或 python cli.py serve
# 打开 http://127.0.0.1:8000
```

首次启动时数据库是空的，页面不会有数据：点页面顶部的「立即采集」（约 1 分钟，8 个城市），
或先跑一次 `python cli.py collect && python cli.py report`。

## 命令行

```bash
python cli.py collect --fresh     # 忽略断点，全量重采
python cli.py collect --no-resume # 不读取断点文件
python cli.py report --date 2026-11-24 --force
python cli.py stats               # 库内统计
python cli.py selftest            # 用构造的异常数据自检校验规则
python cli.py llmtest             # 自检大模型：Key、模型名、流式连通性
```

## 配置

复制 `.env.example` 为 `.env` 后按需修改，全部配置集中在 `app/config.py`。

```ini
DB_ENGINE=mysql
MYSQL_HOST=127.0.0.1
MYSQL_USER=root
MYSQL_PASSWORD=***
MYSQL_DATABASE=weather_daily

LLM_API_KEY=sk-***
LLM_BASE_URL=https://api.deepseek.com
LLM_MODEL=deepseek-flash
```

- `DB_ENGINE=mysql` 时自动建库建表（utf8mb4），SQLite 与 MySQL 共用同一套 SQL，占位符自动转换。
- `LLM_API_KEY` 为空时日报走规则模板，接口与前端表现完全一致，只是在页头标注「模板模式」。
- `LLM_API_KEY` 同时驱动 **AI 出行助手**：填了走真实大模型流式对话，不填走规则意图引擎（结论同样基于真实数值，只是不能自由闲聊）。
  任何 OpenAI 兼容服务都行。DeepSeek 用 `LLM_BASE_URL=https://api.deepseek.com`、`LLM_MODEL=deepseek-flash`（官方当前推荐名，旧教程的 `deepseek-chat` 已从文档移除，填了可能 404）。
  填完运行 `python cli.py llmtest` 自检：会打印可用模型列表、首字延迟，并指出 401/402/404 的具体原因。
- `HTTP_TRUST_ENV=1` 让请求走系统代理；默认直连，直连失败会自动尝试代理。
- `CITY_STALE_HOURS=6`：搜索到的城市数据超过该小时数，详情页会提示「数据可能已过时」。
- **对话上下文不跨访问累积**：每次打开/刷新页面都新开一个会话，`pagehide` 时用 `sendBeacon` 通知服务端清空该会话，下次进来是全新对话。
  单会话内还有双预算兜底：`CHAT_CONTEXT_TURNS=4`（最多带最近 4 轮）+ `CHAT_CONTEXT_MAX_CHARS=1200`（历史总字数上限），
  所以即使用户连续追问几十轮，每次请求的 prompt 也不会越滚越大。异常退出（直接关浏览器、断网）残留的记录由
  `CHAT_SESSION_TTL_HOURS=3` 在服务端定期回收。想演示多轮效果可用 `?session=xxx` 固定会话，此时退出不清空。

## 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/health` | 数据库引擎、大模型配置、定时任务、服务时间 |
| GET | `/api/cities` | 城市清单 |
| GET | `/api/overview` | 统计卡片 + 各城市最新记录 + 数据日期窗口 |
| GET | `/api/series?days=7` | 按城市聚合的连续日期序列（前端趋势图） |
| GET | `/api/weather?city=&status=&start=&end=` | 明细查询 |
| GET | `/api/cities/search?q=` | 城市搜索（任意城市，返回 9 位编码 + 是否已有数据） |
| GET | `/api/city/<code>` | 单城市七天详情 + 数据是否过时 |
| POST | `/api/city/<code>/collect` | 按需采集单个城市 `{name}` |
| POST | `/api/chat` | 流式对话，SSE 返回 `data: {"delta":"…"}`，结束带 `{"done":true}` |
| GET / DELETE | `/api/chat/history?session=` | 对话历史读取 / 清空 |
| POST | `/api/chat/session/close` | 页面关闭时清空该会话上下文（`sendBeacon` 调用） |
| GET | `/api/chat/status` | 当前是真实大模型还是规则引擎 |
| POST | `/api/collect` | 触发采集（后台线程，可轮询进度） |
| GET | `/api/collect/status` | 采集进度 + 断点文件内容 |
| GET | `/api/runs` | 采集任务历史 |
| GET | `/api/reports` / `/api/reports/<date>` | 日报列表 / 详情 |
| POST | `/api/reports` | 生成日报 `{date, force}` |
| GET | `/api/export.csv` | 导出明细 CSV（带 BOM，Excel 直接打开不乱码） |

前端还支持三种直链参数，便于演示与分享：

```
/?q=杭州                              预填搜索词并展开联想
/?city=101310201&name=三亚            直达某个城市的七天详情
/?city=101310201&session=abc&ask=明天要带伞吗   直接发起一次提问
```

## 目录结构

```
weather-daily-system/
├── server.py                 # Flask 入口（REST + 静态页）
├── cli.py                    # 命令行：采集 / 日报 / 统计 / 自检 / 启服务
├── app/
│   ├── config.py             # 配置：城市、数据源、数据库、LLM、调度
│   ├── core/
│   │   ├── db.py             # 数据访问层（SQLite / MySQL 双适配）
│   │   ├── collector.py      # 抓取、解析、重试、断点续跑、按需采集
│   │   ├── citysearch.py     # 城市搜索 + 编码解析 + 双层缓存
│   │   ├── validate.py       # pandas 校验与隔离
│   │   ├── chat.py           # 上下文拼装 + 流式对话 + 规则引擎兜底
│   │   ├── report.py         # Prompt 拼装 + LLM 调用 + 模板兜底
│   │   └── scheduler.py      # 每日定时任务
│   └── web/
│       ├── templates/index.html
│       └── static/{style.css,app.js}
├── data/                     # SQLite 库 + checkpoint.json
├── logs/                     # app.log（启动与请求日志）
└── reports/                  # Markdown 日报
```

## 校验规则

| 规则 | 判定 | 处理 |
| --- | --- | --- |
| 最高/最低温缺失或非数值 | 关键字段缺失 | 隔离 |
| 温度超出 -50 ~ 55℃ | 越界值 | 隔离 |
| 最高温 < 最低温 | 逻辑倒挂 | 隔离 |
| 湿度超出 0 ~ 100% | 越界值 | 隔离 |
| 昼夜温差 > 30℃ | 可疑但可用 | 保留 + 告警 |
| 今日湿度缺失 / 天气现象缺失 | 非关键缺失 | 保留 + 告警 |

隔离记录仍会入库（`status=isolated`），便于复盘采集质量问题，但不会进入日报和趋势图。

## 常见问题

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| 浏览器「拒绝连接 / ERR_CONNECTION_REFUSED」 | 服务没在运行，或启动窗口被关掉了 | 双击 `run.bat`，**窗口最小化不要关** |
| 双击 `run.bat` 后窗口一闪而过 | Python 依赖缺失 | 按窗口提示执行 `pip install -r requirements.txt` |
| 提示「端口 8000 已被占用」 | 已有一个实例在跑，或别的程序占用 | 先访问 http://127.0.0.1:8000；不行就改 `.env` 里 `PORT=8010` |
| 页面能开但没数据 | 数据库为空 | 点页面上的「立即采集」，等进度条走完 |
| 不知道启动时发生了什么 | — | 看 `logs/app.log`，每次启动和请求都有记录 |
| AI 助手里回答到一半停住 | 连接被中断（关页面、切网络） | 半截回答仍会存库并标注 `(partial)`，前端会提示可重试 |
| 模型请求报 `502 / Tunnel connection failed` | 系统里配了已失效的代理，requests 默认会走它 | 程序已优先直连、失败才走代理；仍不行就设 `HTTP_TRUST_ENV=1` 强制走代理 |
| `llmtest` 报 401 | Key 无效或已删除 | 重新创建 Key，注意不要带引号或空格 |

`run.bat` 启动前会先探测 `http://127.0.0.1:8000/api/health`：服务已经在跑就直接提示、不会重复启动；启动成功后自动打开浏览器。

## 说明

- 数据源为中国天气网公开页面，仅用于学习与个人项目演示；生产环境请改用官方授权接口并控制请求频率。
- 页面结构变动时采集器会打印告警并自动切换到备用选择器 / JSON 源，不会整批失败。
- 当前用 Flask 自带开发服务器，本机演示足够；长期部署请换 waitress / gunicorn。
