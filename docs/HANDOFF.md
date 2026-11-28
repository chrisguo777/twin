# Digital Twin — 交接文档

> 目标：模仿 Paxton 在微信回复女友「琳琳宝」（她已知情同意）。纯 Python + uv，无 agent 框架/LangChain，单文件 ≤300 行（已全部满足；`export_contact.py` 曾超长，已拆为 `export_contact`/`export_paths`/`export_collect`）。
> 红线：禁止读 `data/raw`、`data/processed`；test = 最后 90 天，绝不进检索索引；密钥不落盘/不入上下文。

## 环境
- Python **3.12**（pin 于 `.python-version`；因 bge-m3/torch 无 3.14 wheel）。
- 依赖：核心 `pefile/pycryptodome/pymem/zstandard/sqlite-vec/rank-bm25/jieba/numpy`；可选 extra `embed`（sentence-transformers+torch，仅检索建库/评估用）。
- 本地模型：`models/bge-m3`（公开权重，离线用，`.gitignore`）。
- `.gitignore`：`data/ tools/ twin/vendor/ models/`。

## 阶段进度
- **Phase 0 取数**：`twin/wx_key.py`(+`wx_scan.py`,`wx_locate.py`,`vendor/wca_keyref`+`compat/yara.py` 替身) 取密钥 → `wx_decrypt.py` 解密 → `export_contact.py` 导出（路径定位在 `export_paths.py`，解码/收集/统计在 `export_collect.py`）→ `data/raw/linlinbao.json`（41905 条）。`fix_local_type.py` 修位域。详见 `wechat_db_notes.md`。
- **Phase 1 清洗/统计**：`clean.py`→messages.jsonl、`pairs.py`→pairs.jsonl（train 5273/test 658）、`stats.py`→`reports/style_report.md`；`msgtypes.py` 共享。画像 `style_profile.md`。
- **Phase 2 检索**：`embed.py`+`index.py`（dense bge-m3/sqlite-vec + BM25，RRF+时间衰减）。配置 `retrieval_config.md`（dense1/bm25 0.3/half_life365/k8）。评估 `eval_retrieval.py`：配置间无显著差异。
- **Phase 3 生成+判别评估**：`persona.md`（五层）+`facts.md`（Paxton 手填，~2.3k token）→`generate.py`（A/B/C 三组，含 KI-1 约束）→`eval_generate.py`（裁判猜真伪 + 配对 bootstrap）。provider 抽象 `llm.py`（deepseek/claude/gemini/doubao/mock）。

## 关键决策
- **上线策略 = C（仅 persona + facts，不注入检索范例）**。全量 513 评估：A/B/C 的 judge_acc 均 0.42–0.45（<0.5，整体很像）；**三组配对差异 CI 全跨 0 → 检索范例无可测增量**；C 点估计最像（0.419）、架构最简、prompt 最短最省钱。
- **检索层（embed.py/index.py）保留但不进上线路径**，标注"评估证明无增量价值，暂不启用"。
- **不加 cross-encoder 重排**（A 无价值，重排更无必要）。
- KI-1 角色对上率稳定 0.94–0.95（persona 生成约束有效）。
- **迭代经济学**：全量判别评估裁判 Claude ×513 ≈ $3，DeepSeek 生成 ≈ $0.3。以后迭代用更便宜裁判（Claude Haiku / 豆包）+ 100–200 条小样，不每次全量。

## 生成模型
- 生成 = DeepSeek `deepseek-chat`；裁判 = Claude `claude-sonnet-4-5`（可 `--gen-model/--judge-model` 覆盖）。
- ⚠️ 从生成/评估起，聊天内容会发送到云端 API（DeepSeek/裁判）。embedding 仍本地。

## 测试
- `tests/`：71 条合成数据单测（不调真 API、不碰 data）。跑：`uv run --with pytest python -m pytest tests/ -q`。

## Phase 4：接微信（独立分身 bot，方向 A）
传输层用第三方 `tools/weixin-ClawBot-API`（iLink 协议，已审计：仅连 `weixin.qq.com`+`api.deepseek.com`；**已物理删除 DusAPI 第三方退路**）。回复走我们的 **C 组生成**（persona+facts，DeepSeek），外加安全闸门。

**架构现实（重要）**：iLink ClawBot **不是接管个人微信**，而是一个**独立 bot 身份**（`xxx@im.bot`）。消息路径：用户**扫 bot 入口二维码** → 和这个 bot 建立会话 → 用户**直接发给 bot** 的消息才进 `getupdates`；bot 回给该用户（`xxx@im.wechat`）。它**无法**在"你本人↔琳琳宝的真实私聊"里替身（那需个人号逆向，违反微信条款，不做）。

**方向定 A**：做**独立的"Paxton 分身 bot"**，琳琳宝**知情同意**地扫码/添加来和它单独聊（她全程知道是 AI、就是体验）。白名单填她扫码后产生的 `from_id`。

**我们的模块**：`live_session.py`（实时多轮窗口）、`safety.py`（闸门/限速/通知/kill switch）、`wechat_handler.py`（decide 编排）、`wechat_glue.py`（接线）。`tools` 内 `bot.py` 为本地改过的 clone（gitignore）。

**安全闸门边界**：
- **白名单**：只对 `data/live/whitelist.txt`（每行一个 from_id）里的联系人回复；其余只打印 `[发现] from_id=…` 并忽略。
- **严肃话题 / 承诺边界**（`safety.py` 关键词，宁可误升级）：命中 → 不自动回，响铃 + 终端提示，转人工。
- **人工确认**：每条候选先在终端显示，**按 `y` 发送，其它键（含回车/n）跳过**。
- **kill switch**：存在文件 `data/live/PAUSE` 即暂停自动处理，删除恢复。
- **防刷**：同一 from_id 最短间隔 2s、60s 内最多 30 条。
- 回复按 persona **拆多条短气泡**逐条发（间隔 1.2s），发送后回记会话。

**from_id 登记流程**：启动 → 另一账号发消息 → 终端 `[发现] from_id=…` → 写入 `data/live/whitelist.txt` → 重启。

**运行**（详见对话；Windows PowerShell）：
```
$env:DEEPSEEK_API_KEY="sk-..."          # 生成用（bot 自带 client 已不参与回复）
cd tools\weixin-ClawBot-API
uv run python bot.py                      # 终端弹二维码 → 用“被接管的微信号”扫
```
**启动前准备**：设 `DEEPSEEK_API_KEY`（且账户有额度）；`uv sync`（含 aiohttp/requests/qrcode）；persona/facts 已定稿；在交互式终端运行（人工确认要 `input`）；测试用第二个账号发消息。

**注意**：首次跑会真连微信 + 常驻 + 连 DeepSeek（联网，与"碰数据断网"不同；安全重心=只跟微信/DeepSeek 通信，已由删 DusAPI 保证）。

### 绑定模型（重要）
iLink 登录码是**单账号绑定**：`bot_token`+`扫码用户`按账号持久化，**无多用户/第三方入口**。他人扫同一登录码≈用其账号**重新登录绑定（顶号/互斥）**，不是"加入为第二用户"。要两个人各玩 → **各跑一个实例、各自扫码**。

### 运行手册
**一次性准备**
- key 存本地（gitignore）：`Set-Content -Path data\live\deepseek.key -Value "sk-..." -NoNewline -Encoding utf8`
- 白名单：对方扫码后从终端 `[发现] from_id=…` 拷贝，写入 `data\live\whitelist.txt`（每行一个），重启生效。

**模式开关**（env 优先，或改 `wechat_glue.py` 顶部常量一行）
- `TWIN_MODE`：`auto`(默认全自动直接发) / `manual`(逐条终端确认)。
- `TWIN_GATE`：`auto`(默认严肃/承诺话题照常自动回，仅响铃知会) / `manual`(命中转人工不自动发)。

**前台启动**（看日志/候选/知会）
```
cd tools\weixin-ClawBot-API
uv run python bot.py
```
**后台常驻**（全自动下无需交互；建议先前台扫码一次再后台）
```
Start-Process -FilePath "uv" -ArgumentList "run","python","bot.py" `
  -WorkingDirectory "<repo>\tools\weixin-ClawBot-API" -WindowStyle Hidden `
  -RedirectStandardOutput "<repo>\data\live\bot.out.log" -RedirectStandardError "<repo>\data\live\bot.err.log"
```
看日志 `Get-Content data\live\bot.out.log -Wait -Tail 20`；停 `Stop-Process -Id <pid>`。

**暂停/恢复**：`ni data\live\PAUSE`（暂停）/ `del data\live\PAUSE`（恢复）。

**合盖不停**（接电源）：`powercfg /setacvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0; powercfg /change standby-timeout-ac 0; powercfg /setactive SCHEME_CURRENT`。

### iLink 会话过期
- 时长非固定（小时级，`RECONNECT_CONFIG` 是客户端侧调度，非服务端保证）；**会不定期过期，需人工重扫**。
- 过期信号：终端打印 `ret/errcode=-14 ... 进入受控重新登录` 并**重新弹二维码**。在 bot 会话发 `/time` 可查剩余时间。
- 后台模式看不到二维码 → **须盯 `bot.err.log`**；见到 `-14`/二维码即切前台重扫。**无法完全无人值守长跑**（过期必须人重扫）。

### Phase 4 近期修复（2026-10-05）

**KI-5 bot 身份漂移（已修）**
- 根因：删 `weixin_state.json` 或 -14 重登录时传空 `local_token_list` → 每次 mint 新 `ilink_bot_id`，她加的旧身份失联。
- 修复：① state 从 `bak2`（8e19 身份）恢复；② `-14` 路径改为在清空 token 前保存 `_stale_token` 并传给 `login_with_qrcode`，行为与正常续期路径一致。
- 当前运行身份：`08a47d74b36a`（稳定，未再漂移）。

**KI-6 续期窗口期消息回复静默丢失（已修）**
- 根因：`reconnect_in_progress[0]` 为 True 时 `handle_message` 仍正常处理消息，用旧 context_token 发送；iLink 接受（ret:0）但不投递。
- 修复：`handle_message` 在 `flush_outbox` 后、命令解析前加检查，续期中直接 return，消息留服务端待续期后重新进来处理。续期链接发送豁免不受影响。

**KI-7 sendmessage ret:0 静默丢包（协议限制，缓解中）**
- 根因：iLink 协议无端到端投递回执；`ret:0` 只是 API 层成功，不保证消息到达设备。服务端路由状态（`notifystart` 维护）过期后会接受但不转发。非本方实现 bug。
- 缓解：新增 `notifystart_heartbeat_task`，每 30 分钟主动刷新服务端路由在线状态（`TWIN_NOTIFYSTART_INTERVAL` 环境变量可覆盖间隔）。
- 无法根治原因：协议无 ACK 机制；收不到消息时可手动 `/重新连接` 触发一次强制续期（同时调 notifystart）通常可恢复。
- 详见 `docs/known_issues.md` KI-5/KI-6/KI-7。
