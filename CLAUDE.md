# Digital twin chatbot
目标：模仿 Paxton 在微信中回复女朋友（她已知情同意）。
- 禁止以任何方式读取 data/raw 和 data/processed（包括 Read 工具、cat、head、python 打印等）；只用 data/sample 开发
- 测试集 = 最后 90 天，绝不能进入检索索引
- 纯 Python + uv，不使用 agent 框架或 LangChain，每个文件不超过 300 行
- bot 规则：不编造当前活动，不替 Paxton 做承诺；遇到严肃话题，升级通知本人
