# 九坤 GPU 算子赛跟练

队员各用自己的 GitHub 账号提交候选 PR。当前由队长指定的总控统一操作赛场 H20，收 Run 与 Submit 回执并维护正式分。

## 队友提交候选

1. 克隆本私有仓库。从最新 `main` 切出 `<题>/<机制>` 分支，例如 `A/vector-load`。
2. 在 `contests/<场次>/<题>/candidates/` 加入一份单文件 CUDA C++ 源码。在该题 `cards.md` 追加同一候选的迭代卡。按实际题面独立验算全输出，写明命令、种子、条件、退出码和结果。
3. 提交这两项，推送自己的分支，向 `main` 开一个 PR 并填写模板。一份 PR 对应一个候选、一个机制和一个基线 SHA。总控通过 PR 补评测记录。

每题的 `best.cu` 指向最高有效分对应的完整生产源码。总控在正式新高时才更新它，并在 `contests/<场次>/status.md` 记录分数、逐档时间、SHA、回执、总扣次和余额。题面允许团队共享的净化回执放在题目 `receipts/` 中。

## 总控评测

首分先过独立全输出、合规检查与必要赛场 Run。升级使用两次 H20 Run。S1 带现役、同源 A/A 和同方向的 3–6 个变体。S2 冻结同一候选，换独立种子、配平 ABBA 与 BAAB，并按规则做清 L2 对照。依据本场公式和放行门槛才 Submit；同 SHA 的性能复测用 Run。赛场操作、回执核对和卡单恢复见 [Run 与 Submit 实操](docs/run-submit.md)。

## 第一次离线演练

```sh
git switch -c A/toy-vector-load
python -B -X utf8 tools/h20/h20_pair.py summarize examples/pair-log.example.txt --rounds 2 --arms 2 --checks 2
```

用 [离线玩具算子](examples/offline/A/toy_submit.cu) 练习填一张卡。练习材料放在 `contests/offline/A/`，提交源码和卡片后执行 `git push -u origin A/toy-vector-load`，再在 GitHub 点击 **Compare & pull request**，目标分支选 `main`，标题注明「离线演练」。评测员把示例解析结果填入 PR 或迭代卡，正式回执字段写「离线演练」。`examples` 使用合成数据和示例场次。

[平台手册](docs/contest-platform.md) · [跨平台工具](tools/h20/WORKFLOW.md)
