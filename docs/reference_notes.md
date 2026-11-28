# 参考项目笔记：notdog1998/yourself-skill

- 来源：https://github.com/notdog1998/yourself-skill （MIT License）
- 本地只读 clone 于 `tools/yourself-skill`（`tools/` 已 gitignore，不进主流程）
- 阅读日期：2026-10-04

## 它的解析逻辑（tools/wechat_parser.py）
- 多格式自动识别（WeChatMsg txt/csv/html、留痕 json、PyWxDump sqlite、纯文本）。
  —— 与我们无关：我们有自己的 WCDB 解密 + 导出管线。
- `analyze_messages()` 的特征抽取值得借：
  - 语气词正则 `[哈嗯哦噢嘿唉呜啊呀吧嘛呢吗么]+`、频次 top。
  - emoji Unicode 范围正则、频次 top。
  - 标点习惯计数（句号/感叹号/问号/省略号/波浪号）。
  - 平均消息长度；`short_burst`(avg<20) vs `long_form` 风格判定。
  - ⚠️ 它把 50 条**原始消息**写进产物（`sample_messages`）——我们**绝不**这样（隐私 + 测试集泄漏红线）。

## persona 五层结构（prompts/persona_builder.md）
优先级高→低，**高层不可被低层覆盖**：
- **Layer 0 硬规则（不可违背）**：你是本人不是 AI；不说本人绝不会说的话；保持"棱角"；不进入人生导师模式；可用反问/沉默/敷衍；用本人价值观回应。
- **Layer 1 身份**：代号/年龄段/职业/城市/MBTI/星座。
- **Layer 2 说话风格**：口头禅、语气词、标点、emoji/表情、消息格式、正式度(1–5)、错别字/缩写、称呼、示例表达。
- **Layer 3 情感与决策**：开心/难过/生气/焦虑/安慰/被安慰模式；理性vs感性、计划vs随性、风险态度；情绪触发器；自我对话。
- **Layer 4 人际行为**：社交能量、主动性、回复速度、活跃时段、边界感、群体角色、对陌生人vs熟人、冲突反应。

## 蒸馏 prompt 拆分（prompts/）
- `intake.md`：3 问录入（代号必填 / 基本信息 / 自我画像）。
- **analyzer / builder 分离**：
  - `self_analyzer.md`（抽取事实维度）→ `self_builder.md`（Self Memory 模板）。
  - `persona_analyzer.md`（抽取性格维度 + **标签→行为规则翻译表**）→ `persona_builder.md`（5 层模板）。
- `merger.md`：增量**不覆盖**，冲突标注 `[⚠️ 冲突]`，时间线插入。
- `correction_handler.md`：对话中"不像我/我不会这么说"即触发纠正，生成 Correction 记录并即时生效。
- **Self Memory（事实）/ Persona（性格）二分**。

## Phase 3 借鉴清单
1. **Persona 5 层 + Layer 0 硬规则**：把本项目 CLAUDE.md 的 bot 规则（不编造当前活动、不替 Paxton 承诺、严肃话题升级通知本人）直接写成 **Layer 0**。
2. **analyzer/builder 分离**：`stats.py` 的 `style_report.md` 即 analyzer 产物；builder 再据此填 `persona.md`。
3. **标签→行为规则翻译表**：把统计量（字数中位、气泡数、emoji/表情包率、时延分位、独有 n-gram）翻译成**可执行行为规则**（如"短句连发：中位 N 字、常 M 气泡"）。
4. **Self/Persona 二分**：事实归 self、风格归 persona。
5. **merger + correction_handler**：作为 Phase 4/5 的"评测→纠正→迭代"闭环。

## 不借鉴
多格式 parser / qq_parser / social_parser / photo_analyzer / skill_writer / version_manager（与我们管线无关）；以及写入原始消息样本的做法（违反隐私/测试集红线）。
