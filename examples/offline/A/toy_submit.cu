// Fictional contest problem. Its ABI is only for the offline example.
#include <cuda_runtime.h>
#include <stddef.h>

namespace toy_submit {
__global__ void plus_one(const float* x, float* y, size_t n) {
    const size_t stride = size_t(blockDim.x) * gridDim.x;
    for (size_t i = size_t(blockIdx.x) * blockDim.x + threadIdx.x;
         i < n; i += stride) {
        y[i] = __fadd_rn(x[i], 1.0f);
    }
}
}  // namespace toy_submit

extern "C" void solution(const float* x, float* y, size_t n) {
    if (n == 0) return;
    constexpr unsigned threads = 128;
    const size_t tiles = 1 + (n - 1) / threads;
    const unsigned blocks = tiles < 4096 ? static_cast<unsigned>(tiles) : 4096;
    toy_submit::plus_one<<<blocks, threads>>>(x, y, n);
}
