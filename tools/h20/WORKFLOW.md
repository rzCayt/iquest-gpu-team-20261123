# Windows、MacBook 与 H20 工具

## 工具装在哪里

| 环境 | 主力用途 | 开始前核对 |
|---|---|---|
| MacBook Pro | 编辑 CUDA C++、源码检查、队列、回执、计分、用已登录 Chrome 连网页评测 | Terminal（zsh 即可）、`python3 --version`，使用 JS 浏览器帮助程序时核对 Node 和 Codex 的本地 Chrome 能力 |
| Windows | 同一套脚本和已登录 Chrome，有 NVIDIA CUDA 环境时额外做本地编译与验算 | `cmd.exe`、`python --version`、`node --version`，以及需要时的 CUDA Toolkit 和 MSVC |
| NVIDIA Linux 或 H20 | CUDA 编译、真实 GPU 验算、性能诊断 | GPU 型号、架构、驱动/工具链、是否允许 profiler、输入与计时工况 |

Python 3.11+ 运行台账、队列、回执分析和计分，依赖标准库。通用浏览器模块按 Node.js 22+ 使用。MacBook 在本机运行前述 CPU/网页脚本，H20 的 CUDA 编译和计时通过官方网页或队伍有权限的 NVIDIA 机器完成。Apple GPU 或旧版 macOS CUDA 的读数无法用于 H20 成绩。Windows 若要用 `h20_pair.py compile`，另需支持目标架构的 Toolkit、MSVC 和 setuptools。仅在已核对的机器编译，无需为浏览器送评安装 CUDA。[NVIDIA CUDA macOS 支持说明](https://docs.nvidia.com/cuda/archive/10.2/cuda-toolkit-release-notes/index.html)

本机终端从包根目录运行，路径带空格时加引号。JS 帮助程序在 Windows 调用 `python`，macOS/Linux 调用 `python3`。普通 Node 环境可用 `H20_PYTHON` 设定绝对路径。Codex 浏览器会话用所在机器的默认命令，确认它能从 PATH 找到对应解释器。Windows 的浏览器快捷键使用 Ctrl，Mac 使用 Command。Mac 的按键和 Python 分支有离线测试，首次实际连赛场时在正确标签做只读核对和完整源码回读。

## 浏览器和电脑操作插件

1. 在桌面端选择本地执行，打开插件选择器。**Chrome / @Chrome** 用于连接已经登录的队长 Chrome profile。按官方指引安装并连接扩展，打开指定赛场标签，把该标签点名交给助手。第一次只读题名、完整 URL、账号、H20、语言和当前任务状态。
2. **Computer Use / @Computer** 用于确实需要操作桌面应用或原生窗口的情况。macOS 的桌面操作按应用提示授权辅助功能、屏幕录制等权限，优先限定到所需应用。赛场页面首选绑定的 Chrome。已有可用标签时，更新状态、粘贴、提交和收单都在原标签操作。
3. **Browser / @Browser** 是桌面端内置网页工具，适合查公开资料或已经建立登录的独立网页任务。参赛使用已登录 Chrome；插件不可用时，指定提交者手动点官网的可见控件即可。同一账号只有一个提交执行者。
4. 通过官方界面安装插件。配置沿用各自账户与权限。交付包提供本地脚本和说明，Chrome profile、扩展登录态和平台 token 由各自环境管理。[OpenAI 安装与权限说明](https://developers.openai.com/training/walkthroughs/using-your-computer-and-browser) · [Chrome 扩展指南](https://learn.chatgpt.com/docs/chrome-extension)

示例给助手的提示词。先让助手核对实际 URL 再绑定指定标签，在授权范围内用官网按钮。连续处理时，若状态模糊优先回收原 attempt。

> 只用现有 Chrome 的正式比赛标签，先读出场次、题名、登录账号、设备、语言及当前任务状态。核对后再按已授权的 queue 执行。回读完整源码。每个版本只点击一次，看到新回执后绑定并归档。账号有在途时继续收那一单。记录正式终态、分数、每档时间和 SHA。

## 脚本一览

| 工具 | 做什么 | 从哪里用 |
|---|---|---|
| `h20_eval.py` | 预检、冻结 SHA、单账号名额、Run/Submit 状态、回执归档与复盘 | 终端。实际点击由 Chrome 或指定提交者完成 |
| `h20_batch.py` | 多生产者入队、同题同 SHA 去重、抢占预留、启动/暂停、回执统计 | 终端。队列数据库与台账放在唯一提交者的项目根，异机队友交源码和元数据给提交者 |
| `h20_browser.js`、`h20_fast_submit.mjs` | 核对页和编辑器、单发、Run/Submit 收单 | 有本地 Node 文件访问且持有 Chrome 标签对象的 Codex 浏览器会话 |
| `h20_batch_submit.mjs` | 串行处理就绪候选，续跑和优先收原单 | 同一个 Chrome 会话。模块用法见下方 |
| `h20_review.py` | 复盘实现，按正式 ID、SHA、逐档和接收时间统计 | 通过 `h20_eval.py review` |
| `h20_pair.py`、`pair_core.py`、`pair_cuda.cuh` | 生成单文件 Run 对照、解析配对日志、编译/比较资源 | `compose` 和 `summarize` 无需 CUDA，`compile` 和 `diff-sm90` 需要 NVIDIA 工具链。旧题专用子命令需原题目录。 [Run 示例](../../docs/run-submit.md#run-怎么写) |
| `tools/score_priority.py` | 把目标档、预计时间、分数权重和试验成本换算成增分 | 用 `examples/score-plan.example.json` 演练。正式赛用 `mean_capped_ratios`，总时间制练习场按确认公式用 `total_ratio` |

## 离线演练

先用包内的虚构题、源码和保留域名演练。以下命令在 Mac Terminal 运行。Windows 从 `cmd.exe` 执行相同命令，把 `python3` 改成 `python`。如重复演练，用不同的 `--store` 目录。演练只写本地文件。

```sh
python3 -B -X utf8 tools/h20/h20_eval.py --config examples/contest.example.json prepare A Submit examples/offline/A/toy_submit.cu
python3 -B -X utf8 tools/h20/h20_batch.py --config examples/contest.example.json --store examples/local-smoke start --minutes 10 --limit 3
python3 -B -X utf8 tools/h20/h20_batch.py --config examples/contest.example.json --store examples/local-smoke enqueue A examples/candidates.example.json
python3 -B -X utf8 tools/h20/h20_batch.py --config examples/contest.example.json --store examples/local-smoke report
python3 -B -X utf8 tools/score_priority.py examples/score-plan.example.json
python3 -B -X utf8 tools/h20/h20_pair.py summarize examples/pair-log.example.txt --rounds 2 --arms 2 --checks 2
```

预期 `prepare` 回显 SHA、语言、题名和 URL。队列表 A 显示一份 waiting；配对样例给出两项检查、两轮计时和约 0.2 µs 的配对节省。离线演练只使用仓库里的示例。

## 正式配置与脚本调用

复制 `examples/contest.example.json` 到队里的新配置文件，如 `contest.active.json`。按官网实际信息填 `origin`、场次 slug、队长账号名、H20、开始和截止（带时区）、题号映射、完整题名、题 slug、相对项目根的源码目录、按回执顺序排列的 case 字符串、各题分数上限。账号字段是赛场可见名称。按当前规则填禁用头文件，真实题与示例题的目录、基准回执和数值保持独立。每条真实命令显式传 `--config`，同一队列的所有进程传同一组配置。

- `prepare` 打印预检清单，`reserve` 冻结并领取本地名额，`arm` 进入待点击状态。Windows 与 Mac 在同一个本机工作区内通过台账锁协调。队员跨机器交源码，由一个提交者集中入队。账户分工与网页状态都确认后再动手。
- 独占评测标签时，在题页和编辑器就绪后可给 `runCandidate` 或原题页收单的 `submitCandidate` 传 `prestageSource: true`。脚本先验整个源码，再领 20 秒名额，领位后仍核对冻结 SHA 和完整编辑器内容。切题后若完整读回显示旧源码，纯 Chrome 路径在未点击、同一题页且无在途时自动刷新原标签一次。
- 点击后出现并发错误，同时新回执还缺失时，以点击时间、原题页终态及账户历史的新记录核对原 attempt。历史页面可能延迟显现正式单。确认该次确实遭拒后记录拒绝，再接下一单。断线与待确认回执继续收原单。
- 现成工作流使用 `h20_batch.py --config contest.active.json --store QUEUE_DIR start --minutes 60 --limit 20` 启动队伍选定的预算。生产者使用 `enqueue A CANDIDATES_FILE.json`。可选已验项按题和 SHA 去重。汇总用 `report`。停止新单用 `pause`，恢复同队列用 `resume`。当前工具最多 100，单次队列窗口和官网截止按更早者。官网剩余时间以服务器回执为准。
- `status` 为本地台账状态，`slot` 可等待本机名额。点击后由于断线而仍是 armed 或已有链接时，先在原标签恢复收单。手动评测时维护同一份简表，按官网记录链接、SHA 和逐档结果。
- `review --question A --baseline OLD_ID --candidate NEW_ID --changed-case CASE_KEY` 用两个正式 ID 比较改动档。两单同 SHA 时省略 `--changed-case`。未绑定到台账中的正式提交先找回回执与相应源码。

只有指定提交者在 Codex 已初始化且已绑定现有 Chrome 标签的**本地浏览器 JS 会话**中使用下列模块。先核对页面与实际授权。这里的 `tab` 是已选的标签对象，`root` 是本包所在工作区的绝对路径，`configs` 中填正式配置的绝对路径。

```javascript
const { join } = await import("node:path");
const { pathToFileURL } = await import("node:url");
const fast = await import(pathToFileURL(join(root, "tools/h20/h20_fast_submit.mjs")).href);
const batch = await import(pathToFileURL(join(root, "tools/h20/h20_batch_submit.mjs")).href);
const configs = [join(root, "contest.active.json")];

// 队列模式运行一段，先收在途再发下一份已验候选。
const turn = await batch.runBatch(tab, {
  store: join(root, ".h20/team-queue"),
  configs,
  sliceMs: 60_000,
});
```

单发使用 `fast.submitCandidate(tab, {config, question, source, ...fast.fastReceiptRead})`。队列也在题目原页等当前点击产生的新正式链接，读出终态、分数、总耗时和逐档即归档。一次等待约 15.5 秒，超时则保留原 attempt。原页归档记为 `problem_console`。同一份可见页面快照识别本次新链接和终态数据。 原页结果齐全时，脚本用一次台账调用绑定链接及写入终态。只出现新链接时先绑定，随后续收原单。上次归档后立即接下一份已验源码，切题时先确认同一标签已显示目标编辑器。比较速度时分别记录平台评测时长、登记到归档和实际有证据的服务器接收间隔。

已有 attempt 使用 `fast.collectCandidate(tab, {config, attempt, originalTab: tab.id, problemPageReceipt: true})`，`originalTab` 必须是记下的原标签。原页缺结果且正式链接已绑定时，显式传 `allowDetailFallback: true` 恢复详情。Run 使用 `fast.runCandidate(tab, {config, question, source})`，保留返回的 `run`，在同一会话用 `run.saveResult()` 读取，结果为 `null` 时继续收原单。Run 附带配对日志时可给 `saveResult` 传 `{prefix: "H20", output: "本地新的日志文件路径"}`，并用 `h20_eval.py --config CONFIG finish ATTEMPT RECEIPT_FILE` 写台账。

## 同源性能复测

冻结源 SHA 和实际改动档，用同一 H20 Run 配平输入与执行顺序。评测员保留每轮逐档耗时和复测原因。历史赛果可用 `h20_eval.py --config CONFIG review --question A` 查看最高有效回执与已有同源波动。结合[复测判读](../../docs/run-submit.md#同一-sha-怎么复测怎么取最高分)解释正式分差。
