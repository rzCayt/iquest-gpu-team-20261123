# 2026-11-29 正式赛 A–E 逐档基准与 H20 Run 测速

截至北京时间 11:28 已归档的正式回执，五题共 **30 个计分案例**，其中 **29 个官方 BASELINE 已确认**。D 的 `prefill_b4_q2048` 有诊断 Run 实测，官方基准待完整正式回执补齐。

- **官方 BASELINE**取平台正式回执的 `BASELINE` 列，作为逐档计分基准。
- **同版 H20 Run**取诊断版在相应计分形状上测得的完整生产入口中位耗时。按计时日志中的生产 SHA 与正式回执对齐。各题使用自建输入及各自的预热、缓存和采样条件。
- **同版 Submit**取平台正式回执的 `RUNTIME` 列。耗时统一为 µs，1 ms = 1000 µs。

## A · Grouped GEMM + SwiGLU 反向融合

生产版 `A-02`，H20 Run `A-02D2`（`66a0f7d3`）。11 次 CUDA Event 取中位数。结构化输入全输出校验，稠密输入另做 FP64 抽行。 [正式回执](https://competition.iquestlab.com/submissions/cmx17xjvn7ek9bc5p86nk3aoa)

| 计分案例 | 官方 BASELINE（µs） | 同版 H20 Run（µs） | 同版 Submit（µs） |
| --- | ---: | ---: | ---: |
| `shape-a-near_uniform-avg256` | 294.01 | 699.008 | 695.82 |
| `shape-a-near_uniform-avg2048` | 2120 | 5103.904 | 5110 |
| `shape-a-very_skewed-avg256` | 296.56 | 714.464 | 708.18 |
| `shape-a-very_skewed-avg2048` | 2130 | 5133.440 | 5110 |
| `shape-b-near_uniform-avg256` | 954.76 | 1717.248 | 1710 |
| `shape-b-near_uniform-avg2048` | 6760 | 12403.424 | 12430 |
| `shape-b-very_skewed-avg256` | 959.59 | 1756.064 | 1760 |
| `shape-b-very_skewed-avg2048` | 6790 | 12483.231 | 12440 |

## B · Sink Attention

生产版 `B-07`，H20 Run `B-07A`（`63b52297`）。按档刷新缓存，5 次 CUDA Event 取中位数。含周期输入全输出校验及稠密输入 FP64 抽查。 [正式回执](https://competition.iquestlab.com/submissions/cmx19r54waa313krjtcdysueo)

| 计分案例 | 官方 BASELINE（µs） | 同版 H20 Run（µs） | 同版 Submit（µs） |
| --- | ---: | ---: | ---: |
| `prefill_b64_s128_d64` | 89.63 | 165.152 | 164.03 |
| `prefill_b64_short_varlen_d64` | 125.92 | 196.096 | 195.14 |
| `prefill_b1_s4096_d128` | 1010 | 2483.616 | 2470 |
| `prefill_b1_s8192_d128` | 3610 | 9499.040 | 9480 |
| `prefill_b1_s4097_d256` | 2070 | 4819.424 | 4850 |
| `prefill_b1_s8191_d256` | 7180 | 18420.481 | 18540 |

## C · ISA Block-Mean Indexer

生产版 `C-05`，H20 Run `C-05D4`（`26e89583`）。稠密自建输入每档 3 次计时取中位数，另验同分与截断等正确性用例。 [正式回执](https://competition.iquestlab.com/submissions/cmx181ymc7lv9rebcdn8xs84e)

| 计分案例 | 官方 BASELINE（µs） | 同版 H20 Run（µs） | 同版 Submit（µs） |
| --- | ---: | ---: | ---: |
| `prefill_8k` | 400.72 | 2149.504 | 2030 |
| `prefill_chunk_8k_32k` | 1050 | 10523.295 | 10010 |
| `decode_b8_16k` | 42.56 | 177.408 | 138.77 |
| `decode_b32_128k` | 404.51 | 2638.720 | 2140 |

## D · Batch-invariant GQA

生产版 `D-M1`，H20 Run `D-15-M1V`（`5cb7cc03`）。与 D-15 同次配对，表中取 D-M1 臂。正式整单 300 秒超时，已返回前七档明细。 [正式回执](https://competition.iquestlab.com/submissions/cmx19xiewaqhc1o9447t8cjr2)

| 计分案例 | 官方 BASELINE（µs） | 同版 H20 Run（µs） | 同版 Submit（µs） |
| --- | ---: | ---: | ---: |
| `decode_b2_k512` | 12.96 | 22.816 | 19.2 |
| `decode_b1_k8192` | 22.34 | 53.920 | 50.78 |
| `decode_b1_k65536` | 92.03 | 266.304 | 261.38 |
| `decode_b4_varlen` | 155.73 | 447.872 | 444.88 |
| `mixed_decode_prefill4096` | 2790 | 7471.520 | 7510 |
| `mixed_decode_dominant` | 164.95 | 477.440 | 475.34 |
| `prefill_b1_q8192` | 3980 | 9604.768 | 9630 |
| `prefill_b4_q2048` | 待补 | 16560.928 | — |

## E · FP8 MoE 正反向加速

生产版 `E-11`，H20 Run `E-11-13R2V`（`2897686a`）。与 E-13r2 同次配对，表中取 E-11 臂。每档刷新后测 3 次，检查五路输出。 [正式回执](https://competition.iquestlab.com/submissions/cmx19tq9aaf76b4kc5aqni4hw)

| 计分案例 | 官方 BASELINE（µs） | 同版 H20 Run（µs） | 同版 Submit（µs） |
| --- | ---: | ---: | ---: |
| `train-A-uniform` | 7770 | 14493.185 | 14580 |
| `train-A-hot` | 7690 | 14625.408 | 14730 |
| `train-B-uniform` | 25430 | 41838.977 | 42230 |
| `train-B-hot` | 25360 | 42356.129 | 42660 |

## 用同一张 Run 判断候选快慢

1. 冻结现役与候选源码，记录两份 SHA-256。按上表选计分档，用同形状、同数据、同一计时流和相同缓存准备。先用独立参考做完整输出校验。
2. 用 CUDA Event 夹住完整生产入口，覆盖同次调用的打包、清零、计算、同步和写回。每臂按 AB、BA、BA、AB 交替，默认 8 轮。用现役对现役跑一组 A/A，记录测量波动。
3. 按当场允许的诊断方式点击 Run，收齐各档日志与完成标记。保存版本、工况和原始回执。将日志交给脚本，`paired_saved_us` 是逐轮用现役减候选再取中位数，正值越大表示候选节省越多。收益接近 A/A 波动时换种子复测。
4. 结合未封顶档的收益和其他档的回归选版本。需要估分时，用当题公式和各档官方 BASELINE 计算，D 的缺值待补齐后再算整题。正式分以有效 Submit 回执为准。

### 可复制命令

在测速工具仓库根目录离线练习。第一条生成 CUDA 单文件，第二条读取合成日志，预期候选节省 **+0.150 µs**。 [脚本、夹具和示例](https://github.com/rzCayt/jiukun-gpu-contest-playbook-public/tree/2df03183de29acceb8f732499c1f3ed3924a29fc/tools/h20-run) · [真题适配说明](https://github.com/rzCayt/jiukun-gpu-contest-playbook-public/blob/2df03183de29acceb8f732499c1f3ed3924a29fc/tools/h20-run/README.md)

```sh
python -B tools/h20-run/run_speed.py compose --fixture tools/h20-run/toy_run_fixture.cuh --output toy-pair-run.cu
python -B tools/h20-run/run_speed.py summarize tools/h20-run/sample.log --case 4096 --rounds 4
```

实际 H20 对照中，E-13r2 对 E-11 的四档逐轮节省中位数为 +145.793、+86.656、-775.746、-600.770 µs，顺序同上表。train-A 的两档略快，train-B 的两档回退，整题保留 E-11 作对照。
