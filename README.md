# Digital Twin — Paxton 的微信分身

> 目标：把 Paxton 的真实微信聊天风格蒸馏成一个数字分身，用它在微信里以 Paxton 的口吻和女友「琳琳宝」（本名桂兆琳 / Jocelyn，**知情同意**）聊天。她全程知道这是 AI、就是体验好玩。
>
> **本 README 面向接手的人或 agent**：读完能知道项目在做什么、每个文件干嘛、怎么跑、有哪些红线和坑。细节分散在 `docs/`，本文件是索引。

---

## 0. 先读这些（硬约束 / 红线）
- `CLAUDE.md`：项目硬规则（**禁止读 `data/raw`、`data/processed`**；测试集=最后 90 天，绝不进检索索引；纯 Python + uv，不用 agent 框架 / LangChain；bot 规则：不编造当前活动、不替 Paxton 承诺、严肃话题升级）。
- `docs/HANDOFF.md`：**交接文档**，阶段进度 + 关键决策 + 运行手册（最重要，优先读）。
- `docs/known_issues.md`：已知问题 KI-1~KI-7（检索角色错位、检索无增量价值、续期链接重复、`-2` 发送失败+outbox、bot 身份漂移、续期窗口丢回复、`ret:0` 静默丢包）。
- 隐私：`data/`、`tools/`、`twin/vendor/`、`models/` 均 **gitignore**，含真实聊天/密钥/隐私，不入仓库。

## 1. 环境
- **Python 3.12**（`.python-version` 固定；因 bge-m3/torch 无 3.14 wheel）。
- 包管理 **uv**。核心依赖见 `pyproject.toml`；重依赖 `sentence-transformers`(+torch) 在可选 extra `embed` 里（仅检索/评估用，上线不需要）。
- 跑测试：`uv run --with pytest python -m pytest tests/ -q`（全合成数据，不碰真实数据/不联网）。

## 2. 数据流水线（Phase 0 → 4）

```
微信加密库 ──wx_key(取密钥)──▶ wx_decrypt(解密) ──export_contact──▶ data/raw/linlinbao.json
   (Phase 0)                                                              │
                                                     clean ──▶ messages.jsonl
                                                     pairs ──▶ pairs.jsonl (train/test, 最后90天=test)
                                                     stats ──▶ reports/style_report.md
   (Phase 1)                                                              │
                                      style_profile.md ──(人工)──▶ persona.md + facts.md
   (Phase 3 原料)                                                         │
   上线: 微信(iLink bot) ◀── bot.py(第三方传输) ◀── wechat_glue ◀── generate(C组) ◀── DeepSeek
   (Phase 4)                                         + 安全闸门/会话窗口/自动续期
```

- **Phase 0 取数**：`twin/wx_key.py`(+`wx_scan.py` 内存扫描 / `wx_locate.py` 定位 DLL / `vendor/wca_keyref/` 参考取钥 + `compat/yara.py` 纯 Python yara 替身) → `wx_decrypt.py` 解密 → `export_contact.py` 导出（入口；逻辑拆在 `export_paths.py` 路径定位、`export_collect.py` 解码/收集/统计）→ `data/raw/linlinbao.json`（41905 条）。`fix_local_type.py` 修 local_type 位域。算法见 `docs/wechat_db_notes.md`。
- **Phase 1 清洗/统计**：`clean.py`→`messages.jsonl`；`pairs.py`→`pairs.jsonl`（train 5273 / test 658）；`stats.py`→`reports/style_report.md`；`msgtypes.py` 共享（类型→占位符、emoji、n-gram）。画像 `docs/style_profile.md`。
- **Phase 2 检索（已评估=无增量价值，保留不启用）**：`embed.py`(本地 bge-m3) + `index.py`(dense+BM25+RRF+时间衰减)；配置 `docs/retrieval_config.md`；评估 `eval_retrieval.py`。
- **Phase 3 生成 + 判别评估**：`generate.py`(A检索范例/B随机/C无范例三组 + KI-1 约束) + `llm.py`(provider 抽象) + `eval_generate.py`(裁判猜真伪 + bootstrap CI)。**结论：上线用 C（仅 persona+facts），检索无用。**
- **Phase 4 接微信**：见下。

## 3. Phase 4 上线（当前形态）
- **传输层**：`tools/weixin-ClawBot-API`（第三方，腾讯 iLink ClawBot 协议）。**本地改过的 clone**：删除了 DusAPI 第三方退路、硬编码只连 DeepSeek；在 `handle_message` 接入白名单 + 我们的生成；重写 `reconnect_timer_task` 做两段式自动续期。
- **架构现实**：iLink bot 是**独立身份**（`@im.bot`），**不是接管个人微信**。单账号绑定（谁扫码绑谁，互斥，非多用户）。琳琳宝**扫码添加这个分身 bot** 来和它单独聊。
- **我们的接入模块**（`twin/`）：
  - `wechat_glue.py` — 接线：白名单、kill switch、**每次生成注入北京时间**、C 组生成、模式开关。bot.py 只调它的 `WHITELIST / discover / handle / record`。
  - `wechat_handler.py` — `decide()` 编排：kill→白名单→限速→严肃话题闸门→生成→(人工确认)→返回气泡。
  - `live_session.py` — 实时多轮会话窗口 + `split_bubbles`(鲁棒拆气泡)。
  - `safety.py` — 严肃/承诺话题关键词闸门、限速、系统通知。
  - `generate.py` / `llm.py` — C 组 prompt 组装 + DeepSeek 调用（provider 抽象：deepseek/claude/gemini/doubao/mock）。
- **行为**：
  - 入站：文本/emoji/语音(iLink 转写) → 进 DeepSeek 正常回；图片/贴纸/视频/文件 → 不进 DeepSeek，回固定一句"暂支持文字"。
  - 出站：**只能发文本**（多气泡按 ` ⏎ ` 拆开逐条发，模拟连发）。
  - 模式：默认**全自动**（`TWIN_MODE=manual` 切人工逐条确认）；严肃/承诺话题默认**照常自动回+响铃知会**（`TWIN_GATE=manual` 切转人工）。
  - **自动续期**：iLink 会话扫码起 **24h 倒计时**。剩 <3h 自动发续期链接给她、仍未续剩 <1h 再发一次；她也可发 `/重新连接` 手动续。**续期是否真生效取决于服务端行为，尚未实测**（见 known_issues KI-3）。

## 4. 怎么跑上线 bot
```powershell
# 一次性：key 存本地（gitignore）
Set-Content -Path data\live\deepseek.key -Value "sk-..." -NoNewline -Encoding utf8
# 白名单：对方扫码后从终端 [发现] 行拷 from_id，写入 data\live\whitelist.txt（每行一个）

# 启动（前台，首次扫码；后台方式见 HANDOFF）
cd tools\weixin-ClawBot-API
uv run python bot.py          # 终端弹二维码 → 用"要被当作分身的微信号"扫

# 暂停/恢复
ni data\live\PAUSE   /   del data\live\PAUSE
```
- 模型：生成 DeepSeek `deepseek-chat`；评估裁判 Claude（`eval_generate.py --judge-provider`）。
- 完整运行手册（后台常驻、合盖不停、会话过期 -14 信号、绑定模型）在 `docs/HANDOFF.md`。

## 5. 要改分身"人设/行为"改哪里
- **风格/硬规则/行为约束** → `docs/persona.md`（五层；Layer 0 是硬规则，改完**重启 bot** 生效）。
- **事实（身份/关系/雷区/承诺边界）** → `docs/facts.md`（Paxton 手填）。
- **严肃/承诺关键词** → `twin/safety.py`。
- 这两个 md 每次生成整份进 prompt，所以改措辞无需重训，只需重启 bot。

## 6. 文件地图速查
| 位置 | 作用 |
|---|---|
| `twin/wx_*.py`, `export_*.py`, `vendor/`, `compat/` | Phase 0 取密钥 + 解密 + 导出（`export_contact` 入口 / `export_paths` / `export_collect`）|
| `twin/clean.py pairs.py stats.py msgtypes.py` | Phase 1 清洗/配对/统计 |
| `twin/embed.py index.py eval_retrieval.py` | Phase 2 检索（保留不启用）|
| `twin/generate.py llm.py eval_generate.py keyref.py compare_keys.py` | Phase 3 生成 + 评估 |
| `twin/wechat_glue.py wechat_handler.py live_session.py safety.py` | Phase 4 微信接入 |
| `tools/weixin-ClawBot-API/bot.py` | 第三方 iLink 传输层（本地改过）|
| `docs/*.md` | 文档（HANDOFF 最重要）|
| `tests/*.py` | 合成数据单测（71 条，不碰真实数据）|
| `data/` `models/` | 真实数据 / 模型（gitignore）|

## 7. 注意（给接手 agent）
- **绝不读 `data/raw`、`data/processed`**；开发/验证只用合成数据和 `tests/`。
- 密钥（微信库密钥）只在内存，不落盘不打印；DeepSeek API key 存 `data/live/deepseek.key`（本地、gitignore）。
- 改第三方 `bot.py` 前先看它已被本地修改的点（删 DusAPI、白名单接入、续期重写）——别覆盖回原版。
- Phase 2 检索代码**不在上线路径**（评估证明无增量价值），别以为它参与回复。
- 上线是独立 bot、琳琳宝知情同意——这是合规前提，别改成"在真实私聊里替身"（违反微信条款）。
