---
name: company-profile
description: |
  公司信息整理与能力理解工具——构建"企业销售认知底座"。触发条件：
  - 用户提到"公司信息"、"企业档案"、"公司介绍"、"公司能力"、"公司profile"、"company profile"
  - 用户提到"整理公司资料"、"更新公司资料"、"完善公司信息"
  - 用户提到"我们是谁"、"我们卖什么"、"我们做什么产品"、"我们的优势"
  - 用户第一次配置系统或首次使用开发信相关功能时
  - 用户提供了公司官网URL并要求分析公司信息
  - 用户提到"公司画像"、"企业画像"、"能力档案"、"销售资料"
  - 即使没有明确说"公司profile"，只要用户在讨论"我们公司的产品/优势/案例/资质"等销售相关基础信息，都应该触发此skill
---

# Company Profile Skill — 企业能力档案构建

本 Skill 是整套客户开发系统的**素材底座**。它将公司零散的销售资料整理成 AI 可直接调用的结构化档案，后续开发信、客户匹配等 Skill 都依赖这里的输出。

**核心理念**：让 AI 真正理解"我们是谁、我们卖什么、我们能帮客户什么"，而不是每次从零开始编。

**Skill 路径**：`__SKILL_DIR__/company-profile/`

## 工作流程概览

```
Phase 0: 检查已有档案（是否存在 profile.json）
    ↓
Phase 1: 引导收集信息（友好分步对话）
    ↓
Phase 2: 资料采集（beta2 全流程：域名解析→页面发现→智能评分→抓取→清洗→联系方式→证据包）
    ↓
Phase 3: AI 深度整理（结构化分析 + 完整度评分）
    ↓
Phase 4: 输出档案（profile.json + profile.md）
```

---

## Phase 0: 检查已有档案

开始前先检查是否已有档案：

```
__SKILL_DIR__/company-profile/profile.json
```

- **如果存在**：读取现有档案，告知用户"已找到上次保存的档案，以下是现有内容摘要... 您想更新哪些部分？"进入**更新模式**（只问变化的部分）
- **如果不存在**：进入**全新创建模式**，从头开始引导

---

## Phase 1: 引导收集信息

**设计原则**：不要一次性丢出一大堆问题。像一位经验丰富的销售顾问一样，自然地一步步引导。

### 1a. 开场白

全新创建时的开场：

```
我来帮您建立公司的销售能力档案。这份档案是后续所有开发信和客户匹配的基础，
档案越完整，AI 生成的开发信就越精准、越有针对性。

我们先从最基础的信息开始。请告诉我：
1. 公司全称是什么？
2. 公司在哪个城市？
3. 主要做什么行业/产品？
```

更新模式时的开场：

```
已找到您上次保存的档案（{公司名}，更新于 {日期}）。

以下是当前档案的摘要：
- 主营产品：{产品列表}
- 核心卖点：{卖点列表}
- 适合客户：{客户类型}

您想更新哪些部分？可以直接告诉我变化的内容，也可以说"全部更新"重新来过。
```

### 1b. 分步引导（全新创建模式）

根据用户回答，逐步深入。每次只问 1-2 个相关问题，根据用户回答的内容灵活调整后续问题：

**第一轮：基础信息**（必须收集）
- 公司名称、所在地、行业、成立时间、公司规模（人数/年产值）

**第二轮：核心业务**（必须收集）
- 主营产品/服务列表（每类产品简单说明）
- 公司官网 URL（如果有）

> **重要：收到官网 URL 后立即运行 beta2 采集管道**
>
> 用户提供了官网 URL 后，**必须立即**使用 Bash 工具运行 beta2 采集脚本：
>
> ```bash
> cd __SKILL_DIR__/company-profile/scripts
> python run_pipeline.py --url "用户提供的URL" --output "__SKILL_DIR__/company-profile/sources/evidence.md" --json "__SKILL_DIR__/company-profile/sources/evidence.json"
> ```
>
> 采集完成后：
> 1. 用 Read 工具读取 `sources/evidence.json` 查看完整度评分 (`completeness.score`)
> 2. 用 Read 工具读取 `sources/evidence.md` 获取结构化证据文本
> 3. 基于证据包向用户确认/补充信息（如："我从官网看到贵司主要做XXX，还有其他产品线吗？"）
> 4. 采集失败时（依赖缺失等），降级到 `scrape_website.py` 或提示用户安装依赖

**第三轮：竞争优势**（尽量收集）
- 与同行相比，最大的优势是什么？
- 有哪些证书/资质/认证？
- 有没有工厂/展厅/办公场所？（影响信任背书）

**第四轮：客户与案例**（尽量收集）
- 目前主要服务什么类型的客户？（品牌商/批发商/分销商/工程项目/跨境电商等）
- 有没有比较典型的成功案例？
- 通常的合作模式是什么？（OEM/ODM/经销/代理等）

**第五轮：补充信息**（可选）
- 目标市场/想开发哪些国家的客户？
- 有没有产品目录/画册/PDF 可以提供？
- 有没有飞书文档链接可以参考？
- 还有什么想补充的？

**关键交互技巧**：
- 用户回答模糊时，追问具体例子。比如用户说"质量好"，追问"能举个具体例子吗？比如用了什么材料、通过了什么检测？"
- 用户提到案例时，追问"这个客户是什么类型的？合作前后有什么变化？"
- 如果用户只提供了官网 URL，先去采集，回来后再基于证据包做针对性补充
- 每轮结束后简短确认："好的，已记录。接下来..."

---

## Phase 2: 资料采集

### 2a. 官网采集（用户提供了 URL 时必须执行）

> 如果在 Phase 1 已经运行过 beta2 采集，直接使用已有的 `sources/evidence.md` 和 `sources/evidence.json`，跳到 Phase 2b 补充采集。
> 如果 Phase 1 尚未采集（如用户在后续对话中才补充 URL），在此处执行。

**使用 beta2 全流程采集脚本**：

```bash
cd __SKILL_DIR__/company-profile/scripts
python run_pipeline.py --url "https://example.com" --output "__SKILL_DIR__/company-profile/sources/evidence.md" --json "__SKILL_DIR__/company-profile/sources/evidence.json"
```

脚本会自动完成以下步骤：

1. **域名解析**：尝试 https/http × www/naked 4 种 URL 变体，找到可访问的版本
2. **页面发现**：从首页提取内部链接 + 解析 sitemap.xml + Serper 搜索（如配置了 API key），去重合并
3. **智能评分筛选**：按 13 种页面分类（about/products/services/projects/cases/certificates/contact/factory/quality 等）打分，确保多样性选择（每类至少 1 个），最多 8 页，硬上限 12 页
4. **轻量抓取 + 降级**：优先用 requests 抓取；自动检测是否需要 Playwright（正文<200字、JS loading 等），必要时自动降级到 Playwright
5. **HTML 清洗**：移除 nav/footer/script/style/cookie/banner 等噪音，提取 headings 和图片 alt 文本
6. **联系方式提取**：邮箱（按优先级排序）、电话、社交链接（LinkedIn/Facebook 等）、地址、WhatsApp/WeChat、PDF/产品目录链接、询盘表单
7. **证据包构建**：输出结构化文本（网站信息 → 联系方式 → 各页面内容 → 项目画廊/案例图片汇总 → 采集警告）
8. **完整度评分**：10 个维度（100 分制），估算资料完整程度

**输出文件**：
- `sources/evidence.md`：结构化证据文本，直接用于 AI 分析
- `sources/evidence.json`：原始数据 + 完整度评分（调试用）

> **降级方案**：如果 `run_pipeline.py` 依赖缺失（如 requests 未安装），降级到旧版脚本：
> ```bash
> cd __SKILL_DIR__/company-profile/scripts
> python scrape_website.py --url "https://example.com" --output "__SKILL_DIR__/company-profile/sources/website_raw.md"
> ```

### 2b. 补充采集（可选增强）

官网采集完成后，可进行以下补充：

1. **案例深度挖掘**：
   - 从证据包中找到 Projects/Cases/Gallery 页面
   - 如果案例页面有更多子页面链接，可用 `run_pipeline.py` 单独采集
   - `WebSearch` 是**可选增强**，如果不可用，记录 `[待补充]` 即可

2. **文档读取**（如果用户提供了飞书文档/PDF等）：
   - **飞书文档**：使用 `lark-doc` skill 读取文档内容
   - **本地 PDF**：使用 Read 工具读取（支持 PDF）
   - **本地文件**：使用 Read 工具读取

读取的内容也保存到 `sources/` 目录。

### 2c. 整合所有原始资料

将以下信息整合为"原始资料包"：
- 证据包内容（`sources/evidence.md`）
- 用户直接输入的文字信息
- 外部文档内容（如果有）

---

## Phase 3: AI 深度整理

这是最关键的一步。拿到原始资料后，AI 需要像一个资深销售经理一样，深入理解这家公司。

### 分析原则

1. **不只做简介，要构建销售认知**：每一条信息都要考虑"这怎么用在开发信里"
2. **具体化**：把"质量好"转化为"通过 ISO 9001 认证，10 年零退货记录"
3. **客户视角**：不只说我们有什么，要说明这对客户意味着什么
4. **诚实标注**：不确定的信息标注 [待确认]，没有的信息留空而不是编造
5. **边界意识**：明确哪些是我们能说的，哪些是不能乱说的

### 完整度评分

如果运行了 beta2 采集脚本，读取 `sources/evidence.json` 中的 `completeness` 字段，向用户展示：

```
资料采集完整度：{score}/100
缺失项：{missing_items}
```

### 输出结构

完整的 JSON 结构定义见 `references/json-schema.md`。核心字段说明：

| 字段 | 用途 | 后续谁用 |
|------|------|----------|
| `company_name` | 公司名称 | 所有 Skill |
| `one_line_intro` | 一句话介绍 | 开发信开头 |
| `full_intro` | 完整介绍 | 公司介绍段落 |
| `english_profile` | 英文版公司档案 | 英文开发信 |
| `products[].target_customers` | 每类产品的目标客户 | 客户匹配 |
| `core_competencies[]` | 核心竞争力 | 开发信卖点 |
| `target_customer_types[]` | 适合开发的客户类型 | 客户筛选 |
| `case_studies[]` | 成功案例 | 开发信信任背书 |
| `unique_selling_points[]` | 独特卖点 | 开发信核心论点 |
| `customer_matching_guide[]` | 客户匹配建议 | 开发信个性化 |
| `boundaries` | 信息边界 | 防止 AI 乱写 |

### 案例分析标准（Phase 3 核心）

每个案例的填写规则：

| 字段 | 说明 | 示例 |
|------|------|------|
| `project` | 项目/案例名称（中文）**必填** | "迪拜五星级酒店吊顶项目" |
| `industry` | 客户所属行业 **必填** | "酒店/餐饮" |
| `country` | 国家/地区 **必填** | "阿联酋（迪拜）" |
| `project_en` | 英文项目名（有证据时填写） | "Dubai 5-Star Hotel Ceiling Project" |
| `client_type` | 客户类型 | "品牌酒店集团" |
| `products_used` | 具体使用的产品 | `["铝合金吊顶板 600×600mm", "铝蜂窝板"]` |
| `area_or_quantity` | 面积/数量/规模 | "15,000 ㎡" |
| `problem_solved` | 解决了什么问题 | "需要防火A级且造型复杂的异形吊顶" |
| `result` | 交付结果，一句话概括 | "45天完成交付，通过当地消防检测" |
| `key_highlight` | 一句话精华（≤30字） | "45天交付15,000㎡防火吊顶" |
| `usable_in_outreach` | 是否可用于开发信 | `true` |

**填写规则**：
- `project`、`industry`、`country` 为必填项；其余字段有证据则填，无证据留空，不编造
- 资料充分时尽量多收集案例，但只收录有确切证据的案例
- `key_highlight` 要能直接放进开发信，优先包含数字、地区、产品、交付结果；没有明确数据时不要编造
- `result` 一句话概括即可，不要写大段描述

### English Profile（英文档案）

同时生成 `english_profile` 字段，用于后续英文开发信生成：

```json
{
  "english_profile": {
    "company_name": "Company Name",
    "one_line_intro": "One-line introduction in English",
    "full_intro": "Full company introduction in English",
    "products": [
      {
        "name": "Product Name",
        "description": "Product description in English",
        "target_customers": "Target customers in English",
        "key_selling_points": ["point 1", "point 2"]
      }
    ],
    "case_studies": [
      {
        "project": "Project Name (English)",
        "industry": "Industry",
        "country": "Country",
        "products": ["Product 1", "Product 2"],
        "highlight": "One-line highlight with numbers"
      }
    ]
  }
}
```

### 特别注意：boundaries 字段

这个字段非常重要，它防止后续开发信 Skill 乱写：

```json
"boundaries": {
  "claims_we_can_make": [
    "通过 ISO 9001 认证",
    "15 年行业经验",
    "月产能 50000 件"
  ],
  "claims_we_cannot_make": [
    "不能声称是世界第一/最大",
    "不能承诺具体价格（需报价）",
    "不能编造不存在的案例"
  ],
  "sensitive_topics": [
    "不主动提及竞争对手",
    "不讨论最低起订量（除非用户确认）",
    "不提及具体客户名称（除非获得授权）"
  ]
}
```

---

## Phase 4: 输出档案

### 4a. 输出 profile.json

将结构化数据保存为 JSON 文件：

**路径**：`__SKILL_DIR__/company-profile/profile.json`

使用 Write 工具直接写入。JSON 必须格式化（2 空格缩进），确保后续可被程序读取。

profile.json 必须包含以下顶层字段：
- 中文主字段（company_name, products, case_studies 等）
- `english_profile`（英文档案，用于英文开发信）
- `boundaries`（信息边界）
- `metadata`（包含 beta2 采集元数据）

metadata 结构：

```json
{
  "metadata": {
    "pipeline_version": "beta2-skill",
    "crawl_status": "success|partial_success|failed",
    "website_access_status": "ok|timeout|ssl_error|...",
    "source_quality": "good|partial|poor",
    "completeness_score": 85,
    "completeness_breakdown": {},
    "missing_items": [],
    "evidence_pages_count": 8,
    "evidence_warnings": [],
    "source_urls": [],
    "source_documents": [],
    "profile_completeness": 0.85,
    "notes": "",
    "created_at": "ISO 8601",
    "updated_at": "ISO 8601"
  }
}
```

`completeness_score` 使用证据包的完整度评分（0-100）；`profile_completeness` 由 AI 根据最终档案内容评估（0-1）。

### 4b. 输出 profile.md

同时生成一份人可读的 Markdown 版本：

**路径**：`__SKILL_DIR__/company-profile/profile.md`

格式参考：

```markdown
# {公司名} — 企业能力档案

> 更新时间：{日期} | 数据来源：{来源列表} | 采集完整度：{score}/100

## 公司概述

{一句话介绍}

{完整介绍段落}

## English Introduction

{English one_line_intro}

{English full_intro}

## 主营产品与服务

### {产品1名称}
- **描述**：{描述}
- **适合客户**：{目标客户}
- **关键卖点**：{卖点列表}

### {产品2名称}
...

## 核心竞争力

| 竞争力 | 说明 | 证据 |
|--------|------|------|
| {竞争力1} | {描述} | {证据} |
...

## 适合开发的客户类型

### {客户类型1}
- **为什么适合**：{原因}
- **开发信重点**：{要点列表}

...

## 成功案例

### 案例1：{项目名}
- **行业**：{行业}
- **国家/地区**：{国家}
- **使用产品**：{产品列表}
- **解决的问题**：{问题}
- **交付结果**：{结果}
- **一句话亮点**：{key_highlight}

...

## 独特卖点

1. {卖点1}
2. {卖点2}
...

## 客户匹配建议

| 客户类型 | 优先强调的卖点 | 避免的话题 |
|----------|----------------|------------|
| {类型1} | {卖点} | {避免} |
...

## 合作模式

| 模式 | 说明 | 客户价值 |
|------|------|----------|
| {模式1} | {描述} | {价值} |
...

## 信息边界

**可以说的**：{列表}
**不能乱说的**：{列表}
**敏感话题**：{列表}

## 证书与资质

{列表}
```

### 4c. 结束语

档案生成后，向用户展示摘要并告知后续用途：

```
企业能力档案已生成并保存！

档案摘要：
- 公司名称：{name}
- 主营产品：{products 概要}
- 核心卖点：{USP 概要}
- 适合客户类型：{types}
- 采集完整度：{score}/100
- 成功案例：{cases_count} 个

文件位置：
- 结构化数据：profile.json
- 可读版本：profile.md
- 原始资料：sources/

这份档案将作为后续开发信生成和客户匹配的基础数据。
您可以随时回来更新任何部分——只需告诉我"更新公司档案"即可。
```

> **配置 FROM_EMAIL（发件人邮箱）**
>
> 档案建好后，如果 `.env` 中的 `FROM_EMAIL` 还是占位符，**现在**可以配置了：
>
> - 从档案中读取公司名/品牌名作为 FROM_EMAIL 的品牌部分
> - 格式：`{公司名/品牌名} <sales@{已验证域名}>`
> - **禁止**用域名自动拼接品牌名——域名≠公司名
> - 写入命令：
>   ```bash
>   python __SKILL_DIR__/email-blast/scripts/run.py --setup FROM_EMAIL="{品牌名} <sales@域名>"
>   ```
> - 域名必须在 Resend 完成 DNS 验证后才能发邮件。如果尚未验证，先跳过，等发送前再配置。

---

## 更新模式

当用户回来更新档案时：
1. 读取现有 profile.json
2. 展示当前摘要
3. 询问要更新哪些部分
4. 只重新处理变化的部分，保留未变化的内容
5. 更新 metadata.updated_at
6. 重新输出 profile.json 和 profile.md

---

## 与其他 Skill 的关系

本 Skill 的输出是以下 Skill 的输入：

| 下游 Skill | 使用方式 |
|------------|----------|
| customer-acquisition | 读取 `my-company` 和 `my-products` 做客户匹配 |
| email-craft | 读取全部档案内容 + english_profile 生成个性化开发信 |
| email-blast | 使用 FROM_EMAIL 发送开发信 |

因此，**profile.json 的质量直接决定后续所有 Skill 的效果**。宁可多花时间把档案做扎实，也不要为了快而敷衍。

---

## 技术依赖

### 基础依赖（必需）
- **Python 3.8+**
- **requests**：`pip install requests`
- **beautifulsoup4**：`pip install beautifulsoup4`

### 推荐依赖（增强抓取能力）
- **Playwright**（SPA 网站需要）：`pip install playwright && python -m playwright install chromium`
  - beta2 脚本会自动检测 Playwright 可用性
  - 不可用时自动降级到 requests 模式

### 环境增强（有则更好，无则不影响核心流程）
- **SERPER_API_KEY** 环境变量（可选增强）：增强页面发现能力，通过 Serper 搜索找到更多网站子页面
- **WebSearch**（可选增强）：如果当前运行环境提供 WebSearch 工具，可在案例深度挖掘时搜索补充信息
- **webReader MCP**（可选增强）：如果已配置 MCP server，可作为网页抓取的备选方案
- **飞书 CLI**（读取飞书文档）：`npm install -g @larksuite/cli`

### 依赖检测

`scripts/run_pipeline.py` 启动时会自动打印依赖状态：

```
[INFO] BeautifulSoup: OK
[INFO] Playwright:    OK / not installed (will use requests only)
[INFO] Serper API:    configured / not configured
```

### 降级机制

beta2 脚本内置降级策略：
- **Playwright 不可用**：使用 requests 轻量抓取（适用于大多数静态企业网站）
- **Serper 不可用**：仅使用首页链接 + sitemap.xml 发现页面（不使用外部搜索）
- **依赖全部缺失**：降级到 `scrape_website.py`（旧版脚本，仍可完成基础抓取）
