# A 题离线候选卡

- 场次 offline，Toy Plus One，令 (y_i=x_i+1)。候选 `candidates/vector-load.cu`，SHA-256 `e4aa7d06e4b808d2ab4165ad9f4a226e70e67182778c387e6f8027d97ad319e5`。
- 基线 `examples/offline/A/toy_submit.cu`，SHA-256 `11bdeac9ab29afe6e0cbb2f8a42cfdb9510645543bfbd23a44af374a6b798938`。
- 机制为对齐地址用 float4 读写。预期 4096 档节省至少 0.2 µs；独立配对低于门槛或错位路径有回退则留标量基线。0.2 µs 是离线演练门槛。
- 本机 CUDA 12.8、RTX 5060，`nvcc -O3 -std=c++17 -arch=sm_120 -shared` 构建退出 0。种子 2311，Torch 参考 `x + 1` 逐项精确比对，覆盖 n=0/1/513/4096、对齐和错位、尾元素和前后哨兵，5/5 通过。
- 总控登记。合成配对日志 2 项检查、2 轮，解析结果为 +0.2 µs，用于演示 PR 记录格式。S2 与正式回执为离线演练，本候选的 H20 性能待实测。
