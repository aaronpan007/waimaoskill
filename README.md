# Waimao Toolkit — 外贸客户开发 AI 工具包

一套为 AI Agent（Claude Code 等）设计的**外贸客户开发全流程自动化工具**。从整理公司资料、找客户、写开发信到批量发送，全部由 AI 驱动完成。

## 一行命令安装

```bash
bash waimao_toolkit_new/install.sh
```

安装后重启 AI Agent，直接用自然语言开始使用。

## 快速开始

```
你: 帮我建立公司档案
AI: (引导收集公司信息，自动抓取官网，生成结构化档案)

你: 找美国做 LED 的 wholesale 客户，30家
AI: (搜索→抓取→AI分析→展示结果)

你: 给这些客户写开发信
AI: (读取客户数据+公司档案，生成个性化开发信)

你: 发送这些开发信
AI: (预检→展示预览→批量发送→更新状态)
```

## 工作流程

```
company-profile    customer-acquisition    email-craft       email-blast
 整理公司资料  →     搜索目标客户      →   撰写开发信    →    批量发送
  (素材底座)        (V2 数据收集)       (AI生成)          (执行发送)
```

4 个 Skill 有前后依赖关系，建议按顺序使用。每个 Skill 首次使用时，AI 会自动引导完成 API Key 配置。

## 包含的 Skill

### 1. company-profile — 企业能力档案构建

构建"销售认知底座"——后续所有 Skill 都依赖这份档案。

- **Beta2 全流程采集**：域名解析 → 多源页面发现 → 智能评分筛选 → 轻量抓取 + Playwright 降级 → HTML 清洗 → 联系方式提取 → 结构化证据包
- **完整度评分**：10 个维度，100 分制
- **中英文双语档案**：生成 english_profile 用于英文开发信
- **输出**：`profile.json` + `profile.md` + `sources/evidence.md`
- **依赖**：Python + requests + beautifulsoup4（Playwright 可选增强）

### 2. customer-acquisition — B2B 客户获取

搜索目标公司 → 抓取官网 → AI 分析匹配度 → 存储。

- **V2 Pipeline（默认）**：AI 查询扩展 + 5 维加权评分 + 多样性选择 + 深度抓取 + 评分感知分析
- **公司画像联动**：自动加载 company-profile 提升匹配分析质量
- **多客户类型**：manufacturer / supplier / distributor / contractor / installer / brand 等
- **输出**：飞书表格 或 CSV
- **依赖**：Serper API + Replicate API + Playwright

### 3. email-craft — 定制化开发信撰写

根据客户画像 + 本公司档案，为每个客户生成个性化 cold email。

- **AI 生成**：Replicate API 逐封生成，非模板拼接
- **公司档案注入**：自动读取 company-profile 的产品、案例、卖点
- **多语言**：英文 / 中文
- **输出**：写回飞书表格 或 CSV
- **依赖**：Replicate API + lark-cli（可选）

### 4. email-blast — 开发信批量发送

把开发信真正发出去，自动管理发送节奏和状态。

- **Resend API 发送**：批量控制 + 时区策略 + 随机延迟
- **两阶段配置**：基础 API Key → 发送前域名验证
- **逐条状态更新**：每发一封立即更新，中断不丢记录
- **失败重发**：自动筛选失败邮件，一键重发
- **依赖**：Resend API + lark-cli（可选）

## API Key 获取

| Key | 用途 | 获取地址 | 费用 |
|-----|------|----------|------|
| `SERPER_API_KEY` | Google 搜索公司 | https://serper.dev | 免费 2500 次/月 |
| `REPLICATE_API_TOKEN` | AI 分析 + 生成开发信 | https://replicate.com/account/api-tokens | 按量计费 |
| `RESEND_API_KEY` | 邮件发送 | https://resend.com/api-keys | 免费 100 封/天 |

## 安装

### Claude Code（默认）

```bash
bash waimao_toolkit_new/install.sh
```

默认安装到 `.claude/skills` 目录。

### 自定义安装目录

```bash
bash waimao_toolkit_new/install.sh --target-dir .my-agent/skills
```

### Windows

```cmd
waimao_toolkit_new\install.bat
waimao_toolkit_new\install.bat --target-dir .my-agent\skills
```

### 安装后

1. **配置 API Key**：编辑项目根目录的 `.env` 文件（安装脚本会自动创建模板）
   ```env
   SERPER_API_KEY=your_key
   REPLICATE_API_TOKEN=your_token
   RESEND_API_KEY=your_key
   FROM_EMAIL=Brand Name <sales@yourdomain.com>
   ```
2. **安装 Python 依赖**：
   ```bash
   pip install requests beautifulsoup4 python-dotenv replicate playwright
   python -m playwright install chromium
   ```
3. **（可选）安装飞书 CLI**：用于飞书表格存储，不安装时可降级为 CSV
   ```bash
   npm install -g @larksuite/cli
   ```
4. **重启 AI Agent** 使 Skill 生效

## 文件结构

```
waimao_toolkit_new/
├── README.md                              # 本文件
├── .env.example                           # 环境变量模板
├── install.sh                             # Linux/Mac 安装脚本
├── install.bat                            # Windows 安装脚本
└── skills/
    ├── _shared/
    │   ├── setup_env.py                   # 统一环境变量管理
    │   └── csv_utils.py                   # CSV 工具
    ├── company-profile/
    │   ├── SKILL.md                       # Skill 定义（4 阶段工作流）
    │   ├── profile.json.example           # 档案模板
    │   ├── references/
    │   │   └── json-schema.md             # JSON Schema 定义
    │   └── scripts/
    │       ├── run_pipeline.py            # Beta2 全流程采集（主）
    │       └── scrape_website.py          # 简单抓取（降级备用）
    ├── customer-acquisition/
    │   ├── SKILL.md                       # Skill 定义（V2 Pipeline）
    │   ├── .env.example
    │   └── scripts/
    │       ├── run.py                     # 主编排器（V2 默认）
    │       ├── search_companies.py        # Serper 搜索
    │       ├── scrape_websites.py         # Playwright 抓取
    │       ├── analyze_companies.py       # Replicate AI 分析
    │       ├── store_results.py           # 结果存储
    │       ├── utils.py
    │       └── config.json.example
    ├── email-craft/
    │   ├── SKILL.md                       # Skill 定义
    │   ├── .env.example
    │   ├── references/
    │   │   └── README.md                  # 参考邮件说明
    │   └── scripts/
    │       ├── run.py                     # 主编排器
    │       ├── generate_emails.py         # Replicate AI 生成
    │       ├── read_feishu.py             # 读取飞书
    │       ├── write_feishu.py            # 写回飞书
    │       ├── csv_io.py                  # CSV 读写
    │       ├── utils.py
    │       └── config.json.example
    └── email-blast/
        ├── SKILL.md                       # Skill 定义
        ├── .env.example
        ├── references/
        │   └── resend-guide.md            # Resend 配置指南
        └── scripts/
            ├── run.py                     # 主编排器
            ├── send_emails.py             # Resend API 发送
            ├── check_env.py               # 环境预检
            ├── read_pending.py            # 读取待发送
            ├── update_status.py           # 状态回写
            ├── timezone.py                # 时区策略
            └── utils.py
```

## 降级策略

每个 Skill 都设计了优雅降级：

| 场景 | 降级方案 |
|------|----------|
| Playwright 未安装 | requests 轻量抓取（静态网站够用） |
| Serper API 不可用 | customer-acquisition 降级到 V1 确定性查询 |
| Replicate API 不可用 | customer-acquisition V2 自动降级到 V1；email-craft 降级为 AI agent 直接生成 |
| 飞书 CLI 未授权 | 全流程降级为 CSV 文件模式 |
| 邮件域名未验证 | email-blast 停止发送，输出配置指引 |

## 注意事项

- 本工具包不包含任何用户特定数据（profile.json、config.json、CSV 等）
- 安装脚本会自动将 SKILL.md 中的 `__SKILL_DIR__` 占位符替换为实际安装路径
- 首次使用每个 Skill 时，AI 会自动引导完成配置（`--setup` 流程）
- company-profile 不依赖 API Key，只需 Python + requests + beautifulsoup4 即可运行
