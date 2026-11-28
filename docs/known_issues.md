# 已知问题

## KI-1 检索角色错位（主语被表面相似度抹平）

- **现象**：查询 "宝宝我今天好累" 时，排第一的样本 id=4438（"宝宝今天累啦"）是**角色错位**——
  那条里是**她在问我累不累**，而不是她自己累。情境主语相反，却因表面措辞高度相似被排到最前。
- **原因**：dense（bge-m3 语义相似）和 BM25（词面重合）都只比**表面相似度**，
  "谁累"这类主语/指代差异被抹平；表面越像，越容易把角色相反的样本判为最相关。
- **影响面**：这是相似度检索的通病，不止这一条；越是高频亲密场景（累/困/想你等）越明显。
- **处理计划**：
  1. **Phase 3 生成 prompt 约束**：范例只用来学**语气/措辞/节奏**，内容必须针对**当前**这条消息作答，
     不照搬范例的事实/主语。
  2. **评估阶段**：对比"有/无 cross-encoder 重排"（如 bge-reranker-v2-m3）对回复质量的影响。
  3. **兜底**：若重排仍不够，再考虑**建库时给样本打情境标签**（如 谁累/谁问/情绪极性），
     检索时按标签过滤或加权。
- **当前状态**：暂不在检索层修；默认权重已调为 dense 1.0 / BM25 0.3 降低词面噪声，
  角色错位留待 Phase 3 生成约束 + 评估阶段重排实验。
- **结果（Phase 3 全量评估）**：KI-1 角色对上率稳定 **0.94–0.95**，persona 的 KI-1 约束有效。
  且因**检索范例整体无可测增量价值**（见 KI-2），上线用 C（无范例），KI-1 不再是检索层问题；
  cross-encoder 重排**不做**。

## KI-2 检索范例对生成无可测增量价值

- **现象**：Phase 3 全量 513 判别评估，A(检索范例)/B(随机范例)/C(仅 persona) 的 judge_acc
  均 0.42–0.45（<0.5，整体像）；但 **A/B/C 三组配对差异的 95% CI 全部跨 0**；C 点估计最像(0.419)。
- **解读**：随机范例也带 Paxton 风格，检索相对随机的"情境匹配"价值在生成层**测不出**；
  persona + facts 已足以支撑风格，范例反而增加 prompt 成本与串味风险。
- **决策**：**上线用 C**（不注入范例，砍掉检索层）。`embed.py/index.py` 保留在仓库但
  **不进上线路径**，标注"评估证明无增量价值，暂不启用"；如将来情境匹配需求变化可重启。

## KI-3 续期链接短时间内重复发送

- **现象**：自动续期时，短时间内给她发了多条续期链接。
- **根因**：**不在定时器层**（两段式 `renew_sent_3h / renew_sent_1h` 已去重、每周期重置、token 变化重开）。
  真因在 `tools/weixin-ClawBot-API/bot.py` 的 `do_reconnect` 内部——`login_with_qrcode` 有"二维码过期自动刷新"
  循环（最多 `MAX_QR_REFRESH_COUNT=3` 次），**每刷新一次就回调 `deliver_qrcode` 发一次** → 一次 `do_reconnect`
  就可能连发 2–3 条。
- **修复（两轮）**：
  1. 先加 `qr_delivered` 一次性标记——"单次 `do_reconnect` 只发一条"。**但这把"二维码过期后刷新出的新链接"也挡了**
     → 她只拿到第一条、过期后就收不到新的（KI-3b）。
  2. 改为 **`last_sent` 按内容去重 + `force_new` 区分场景**：
     - 自动续期：只跳过"内容完全相同"的重复；**过期刷新出的新链接(内容不同)一定发** → 她始终有可用链接。
     - 手动 `/重新连接`：`force_new=True` **强制发新链接、无视去重**（`do_reconnect` 的 `qr_delivered`/`last_sent`
       本就是局部变量、每次调用重置，手动=新调用必发）。
- **现状保证**：定时器层每周期"剩<3h"/"剩<1h"各最多触发一次（`renew_sent_3h/renew_sent_1h`，续期成功后重开周期归零）；
  调用层只去重"完全相同内容"，过期换码必发；手动必发。
- **已知次要边界**：自动 `do_reconnect` 进行中（最多 ~8min 轮询窗口）时，手动 `/重新连接` 会回"请稍候"
  （`reconnect_in_progress` 单飞保护，避免两套登录并发）；但该窗口内自动流程已在给她发刷新链接，窗口结束后手动即可用。
- **仍未验证（承接 Phase 4）**：会话未到期时重扫服务端是否返回 `confirmed`（真续、24h 重置）还是
  `binded_redirect`（沿用旧 token、不续）。若为后者，提前重扫续不了，需回退到"过期后重扫全新码"或加邮件兜底。
  实测方法：会话内发 `/重新连接` → Y → 扫 → `/time` 看是否跳回 ~24h。

## KI-4 sendmessage `ret=-2 prepare failed` + 降级打印导致她收不到（连接"时好时坏"）

- **现象**：`sendmessage` 有时 `ret:0` 有时 `ret:-2 prepare failed`，她那边时好时坏收不到，一直要
  `/重新连接` 才恢复。
- **根因（不是连接/不是 bot_token/不是 from_id 变）**：
  1. `-2 prepare failed` = 服务端拿到的 **`context_token` 已失效/过窗**。`context_token` 是"按单条来信
     发放的回复凭据"，有效期很短。代码里只有 `-14` 被当作 token 失效（受控重登录），**`-2` 落到
     `send_msg_safe` 的"降级打印"分支 → 只打到终端，她永远收不到**。
  2. 两类触发：**主动发**（续期链接/"续上啦"/提醒）用 `last_contact` 里的旧 `context_token`，她不是刚
     发过消息时几乎必 `-2`；**回复她**用的是新鲜 token，但一条回复拆多气泡复用同一 token + 每条 1.2s +
     等生成，长回复后半截易过窗 → 半截 `-2`。
  3. `/重新连接` 之所以"恢复"：其实是她为重连又发了一条消息**刷新了 `context_token`**，不是传输层被修好。
- **诊断佐证**：whitelist 的 from_id、state 的 `ilink_user_id`、`last_contact.from_id` 三者一致
  （`o9cq…@im.wechat`），`ilink_bot_id`（`8e19…@im.bot`）稳定 → **不是白名单/from_id 问题**。她的 from_id
  是绑 `ilink_bot_id` 的 OpenID，续期沿用同一 bot 身份时不变；只有 `ilink_bot_id` 真变才会失配。
- **修复**：
  1. `send_msg_safe`：非 `-14` 失败（含 `-2`）**现取最新 `context_token` 自动重试**（`SEND_RETRIES=2`，带退避）；
     `-14` 仍向上抛触发受控重登录。
  2. **待投递队列** `twin/outbox.py` → `data/live/outbox.json`（已 gitignore，只存外发文本，不碰 raw/processed）：
     重试仍失败**入队 + 响铃告警本人**（不再只打印）。她**下次来信带新鲜 token 时，先按原顺序补发积压**
     （`flush_outbox`，`ack_front` 只移除已发成功部分，保证不乱序、不重发），再处理新消息。进程重启不丢。
  3. 多气泡**每条现取最新 `context_token`**，间隔 `1.2s→0.8s`，`MAX_BUBBLES=6`（超出合并进最后一条）。
  4. **护栏**：`ilink_bot_id` 变化（≈她 from_id 可能失效）时响铃 + 终端显式告警，提示确认白名单，避免静默失联。
- **边界/未尽**：若 `ilink_bot_id` 真变，`whitelist.txt` 仍需**人工更新 + 重启**（只告警不自动改）；
  积压补发依赖她"下次来信"刷新 token——长期不来则一直留队列（不丢，但不会主动送达，受 iLink 回复窗口限制）。
- **测试**：`tests/test_outbox.py`（7 条，FIFO/部分补发/重启持久化/坏文件兜底，不连网不碰 data）。
- **真机自测开关**：启动前 `set TWIN_FORCE_SEND_FAIL=3`（=1 次初发 + 2 次重试 → 整条必失败入队），
  触发一次回复看是否 `[待投递]` 响铃 + 落 `data/live/outbox.json`；再让她发一条，看是否
  `[补发] … 积压已全部补发`（按原顺序）。计数耗尽后自动恢复，仅本地自测用，默认 0 关闭。

## KI-5 iLink bot 身份漂移（重启换新 ilink_bot_id）

- **现象**：每次删 `weixin_state.json` 后重启，`ilink_bot_id` 都不同（`8e19…→55dd…→9d89…`）。她手机上加的是旧身份，bot 换了新身份，两边不在同一会话，她收不到任何回复。
- **根因**：
  1. **主根因**：`weixin_state.json` 被删 → 启动时 `local_token_list` 为空 → 服务端找不到既有账号 → mint 全新 `ilink_bot_id`。
  2. **代码 bug（-14 受控重登录路径）**：`bot.py` 第 1608 行 `-14` 触发的 `login_with_qrcode` 传了空列表 `[]` + `existing_state={}`（清空后才调），也会在每次 token 真到期时 mint 新身份。
- **修复**：
  1. **A（state 恢复）**：把 `weixin_state.json.bak2`（含 `8e19` 稳定身份）覆盖当前 state；当前 9d89 state 备份为 `weixin_state.json.bak3`。
  2. **B（代码）**：-14 路径在清空 `bot_token` 前先取出 `_stale_token = bot_token_ref[0]`，传 `[_stale_token]` + `existing_state=runtime_state`，与正常续期路径行为一致。
- **护栏**：`do_reconnect` 已有 `ilink_bot_id` 变化检测，变化时响铃告警并提示更新白名单。
- **现状**：当前运行身份稳定（`08a47d74b36a`，未再漂移）。

## KI-6 续期/重连窗口期消息静默处理丢回复

- **现象**：`/重新连接` 触发后，她在续期等待期间发的消息，bot 用旧 context_token（路由未稳定）发出回复，iLink 返回 `ret:0` 但消息未到达她手机。
- **根因**：续期期间 `reconnect_in_progress[0]` 为 True，但 `handle_message` 仍正常处理消息、生成回复、用已建立会话的旧 context_token 发送。iLink 协议接受请求（ret:0）但路由断裂时不投递——无法从返回值识别。
- **修复**：在 `handle_message` 里，`flush_outbox` 之后、命令解析之前，检查 `reconnect_in_progress[0]`：若为 True，只更新 `last_contact`（保住最新 context_token），直接 `return`；不生成、不发送。`deliver_qrcode`（续期链接）豁免不受影响。续期完成后消息在下一轮 `getupdates` 自然重新进来，这时用新鲜 context_token 正常处理。
- **边界**：此修复只保护续期窗口期内新到达的消息；续期前已用旧 token 发出的消息（ret:0 但未送达）无法追回，属于 KI-7 范畴。

## KI-7 sendmessage ret:0 静默丢包（非续期场景）

- **现象**：正常对话（无续期/重连触发），`sendmessage` 返回 `ret:0`，终端日志"已发送"，但她手机上完全收不到。非随机触发条件不明，已实测在首次对话开始后约 20 分钟的正常消息中发生。
- **根因**：**iLink 协议层限制，不是 ClawBot-API 实现 bug**。协议规范明确（`weixin-openclaw-api-py-docs.md` §2.7.1）："不能只凭 HTTP 200 判断消息已经投递"。sendmessage 的 `ret:0` 只表示 API 层接收，iLink 服务端后续路由到设备没有回执通道。具体失败模式推测为：
  1. 服务端路由状态（`notifystart` 维护的在线标记）过期 → 接受但不转发
  2. 服务端会话内部状态与客户端不一致，但不返回 -14
  - iLink 官方客户端（Node.js）也面临同样限制，不是我方实现的缺陷。
- **outbox.enqueue 为何从未触发**：outbox 只兜住 `ret≠0` 的硬失败，`ret:0` 的软失败（API 成功但不投递）绕过了所有现有的失败检测，文件从未被创建正是这个原因。
- **缓解（非根治）**：新增 `notifystart_heartbeat_task`，每 `NOTIFYSTART_INTERVAL` 秒（默认 1800s，可由 `TWIN_NOTIFYSTART_INTERVAL` 环境变量覆盖）主动调用 `notifystart`，刷新服务端路由在线状态。这是在 iLink 协议约束下能做到的唯一降概率手段。
- **无法完全根治原因**：iLink 没有端到端投递回执 API；`sendmessage` 响应只有 `ret`/`errcode`，无 message ACK 或 delivery status。改写协议不在我方能力范围内。
- **监控建议**：如 bot 长时间运行后她反馈收不到消息，可先发 `/重新连接` 强制续期一次（会触发 notifystart），观察后续消息是否恢复送达；若恢复，说明是路由状态过期触发的 KI-7。
