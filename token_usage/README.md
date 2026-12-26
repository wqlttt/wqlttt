# 双机 Token 统计

MacBook 和 Mac mini 各自采集本机用量，两边都可以在每天 23:45 运行。最后推送成功的那台电脑会用两份最新统计更新主页图表。只需要本机能访问 GitHub。

## 接入 Mac mini

准备 Python 3.9 或更新版本、Git、GitHub CLI 和 zstd。用 `gh auth status` 确认当前账号是仓库所有者。首次在 Mac mini 上运行以下命令可以补录本机历史并验证推送。

```sh
gh repo clone wqlttt/wqlttt "$HOME/Documents/Codex/token-profile"
python3 "$HOME/Documents/Codex/token-profile/token_usage/sync.py" --device mac-mini --push
```

如果已有这个仓库的本地副本，直接在该目录运行 `python3 token_usage/sync.py --device mac-mini --push`。定时任务只需执行 Python 那一行。去掉 `--push` 可先在本机检查。MacBook 使用 `--device macbook`。设备名决定要写的数据文件。不要让两台电脑使用相同的设备名。

## 同步规则

- 日期按北京时间 UTC+8 计算。每次回扫可读取的日志，包括归档、跨日会话和上次推送后的记录。当天 23:45 后的用量在下一轮补入。
- `data/history.json` 保存旧主页的双机合计。旧统计最后一天是 2026-11-25，按当时导出时间 01:47 处理该日已有的 Anthropic、xAI 用量。更早的双机数据只计一次。另补旧图首日前的记录和 MacBook 旧统计未覆盖的独立来源。
- `data/macbook.json` 和 `data/mac-mini.json` 各自存放日期、工具、供应商和 Token 数，首次上传时创建。此仓库公开，发布内容不包含对话、文件路径、账号标识或请求明细。每个设备按日期和工具保留较完整的一份。历史日志清理、重复执行或过期快照不会使总数回退。如需下调错误数字，需要单独校正对应统计。
- 每次推送前读取最新 main。只提交本机汇总、年度 SVG 和 README 的图片版本。若另一台设备先提交，重新取最新 main 合并，最多尝试五次。无变化时跳过提交，始终保留另一台设备的数据。
- 只使用本地可核实的用量。涵盖 Codex 会话及压缩归档、Claude Code、Claude 桌面会话、CC Switch、Antigravity、DeepSeek Shell、Cursor、Kilo、OpenCode、Kiro 和 Gemini CLI 的受支持格式。无用量的模型或产品不按聊天长度估算。已删除、未写入本地或只保存额度百分比的用量无法还原。
- Codex 按请求用量计，缓存读取已含在输入中。Claude 以消息 ID 去除流式重复，另计缓存读写。同一工具的本地会话和代理账本按日取较大值。Cursor 在两台机器的账号缓存与本地运行记录总和之间按日取较大值。这样可减少常见的重复计数，无法精确区分同一天部分重叠的记录或多个独立账号。
- 旧图以供应商为主。新增用量把 Cursor、Antigravity 分别归到自己的系列，其他应用尽量按模型供应商归类。图例显示前五项及其余合计。

## 验证

`python3 token_usage/test_sync.py` 在临时目录中使用模拟数据测试合并和并发推送，不访问 GitHub。
