# 微信 4.x 本地库解密调研笔记

> 本文件只记录算法与结构，不含任何密钥、聊天内容或个人数据。
> 参考实现：LifeArchiveProject/WeChatDataAnalysis（v2.8.0），仅参考其纯 Python 解密逻辑，
> 不使用其 Electron 外壳 / 原生 DLL / 遥测 / 许可证联网 / AI 组件。

## 工具现状（为什么自己写）

- `ycccccccy/wx_key` 及其整个 fork 网络（802 个仓库，含 `violetcherry/wx_key`）于 2026-06-30
  被腾讯以 DMCA（规避技术保护措施）整体下架。上游仓库现仅剩一篇讽刺 README，无代码、无 Release。
- PyPI 上的 `wx_key` 包同样已下架（404）。
- `wechat-dump-rs` 也在更早的一次 DMCA 中被下架。
- 结论：外部取密钥工具已不可得；改为在本地自建纯 Python 流程（取密钥 + 解密 + 导出）。

## 取数据库密钥（Windows，内存扫描）

微信 4.x 把 SQLCipher 口令（32 字节）保存在自身进程堆内存里。恢复步骤：

1. 定位运行中的微信进程（`Weixin.exe`）。
2. 遍历进程内 `MEM_COMMIT + MEM_PRIVATE` 的可读内存区域。
3. 用“指针桩”特征定位密钥地址。特征是一段 32 字节结构：
   - 低 8 字节：指向密钥的指针（高 2 字节为 0）
   - 其后 `00 * 10`
   - `20 00 00 00 00 00 00 00`（u64 = 32，密钥长度）
   - `2f 00 00 00 00 00 00 00`（u64 = 47）
   纯 Python 做法：搜索锚点 `b"\x00"*10 + pack("<Q",0x20) + pack("<Q",0x2f)`，
   其前 6 字节 + 锚点前 2 字节组成指针，解引用后读 32 字节即候选口令。
4. 逐个候选用“页 1 HMAC 校验”验证（见下）；命中即为口令。

### WeChat 4.1+ 的 XOR 掩码（可选）

部分版本的内存口令需与一份“内部 DLL key”做 XOR 才是真正口令。内部 key 藏在 `Weixin.dll`
的代码段里，特征是连续 4 条 `48 BA <8字节>`（`mov rdx, imm64`）后接 `48 85 C0`（`test rax,rax`），
把 4 个 imm64 拼成 32 字节即候选。做法：对候选口令同时尝试「原值」与「原值 XOR 各 DLL key」。
4.0 版本通常原值即可通过校验，无需 DLL key。

## SQLCipher / WCDB 参数（微信 4.x）

- 页大小 `PAGE_SIZE = 4096`
- 盐 `SALT_SIZE = 16`（位于第 1 页开头 16 字节）
- 每页尾部保留 `IV(16) + HMAC-SHA512(64) = 80` 字节
- 派生 enc_key：`PBKDF2-HMAC-SHA512(口令, salt, 256000 轮, 32 字节)`
- 派生 mac_key：`PBKDF2-HMAC-SHA512(enc_key, salt XOR 0x3A, 2 轮, 32 字节)`
- 页 HMAC 校验范围：`page[off : 4096-80+16]` + `小端 u32(页号)`；
  其中第 1 页 `off = 16`（跳过盐），其余页 `off = 0`。期望值在 `page[4096-80+16 : +64]`。
- 解密：对每页取页尾 IV，`AES-256-CBC` 解密 `page[off : 4096-80]`。
- 导出为明文 SQLite：第 1 页前缀替换为 `b"SQLite format 3\x00"`，页尾 80 字节补零。
- 口令形态自适应：有的库里内存口令即 enc_key（原值 + 2 轮 mac），有的是需 256000 轮派生的口令；
  用页 1 HMAC 分别尝试两种模式判定。

## WAL 快照合并

微信运行时最新消息在 `*.db-wal` 里。需把 db + wal 复制出来后合并出一致快照：

- WAL 头 32 字节：magic（`0x377f0682` 小端 / `0x377f0683` 大端）、version `3007000`、页大小。
- 逐帧遍历（帧 = 24 字节头 + 一页）；帧头 salt 与 WAL 头 salt 不符即到达回收尾部，停止。
- 帧校验和用累加算法校验；只采纳“已提交”（帧头 db_size 非 0）且校验通过的帧。
- 未提交的尾帧不进入输出。

## 文件位置与表结构

账号目录：`<xwechat_files>\<wxid>\db_storage\`

- 联系人库：`MicroMsg.db` 或 `contact.db`
  - 表 `contact`：`username`、`remark`（备注）、`nick_name`、`alias`、`local_type`
  - 按备注找人：`SELECT username FROM contact WHERE remark = ?`
- 消息库：`message\message_*.db`、`message_*.db`、`MSG*.db`
  - 每个会话一张表，表名 `Msg_<md5(对方username)>`（也可能 `Chat_<md5>` 前缀，md5 为小写 hex）
  - 字段：`local_type`（消息类型）、`message_content`、`compress_content`（zstd，magic `28 b5 2f fd`）、
    `create_time`（unix 秒）、`sort_seq`、`local_id`、`real_sender_id`
  - 发送方：`LEFT JOIN Name2Id n ON real_sender_id = n.rowid` 得 `n.user_name`；
    1 对 1 会话里 `user_name == 对方 username` 即对方，否则本人。
- 常见 `local_type`：1=文本；3=图片；34=语音；43=视频；47=动画表情；49=引用/链接/文件/转账等复合；
  10000=系统提示。非文本消息只保留类型码，content 置空。

## 依赖（纯 Python）

- `pymem`：定位微信进程、打开句柄（内存读取用 ctypes + kernel32）
- `pycryptodome`：PBKDF2-HMAC-SHA512、AES-256-CBC
- `zstandard`：解压 `compress_content`
- 标准库 `sqlite3` 读解密后的明文库
