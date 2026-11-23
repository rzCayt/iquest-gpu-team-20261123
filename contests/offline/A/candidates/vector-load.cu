// base: 11bdeac9  change: aligned float4 input and output
// expect: measure the aligned n=4096 case against the scalar entry
// closed-check: synthetic rehearsal of an alignment-dependent optimization
#include <cuda_runtime.h>
#include <stddef.h>

namespace {
__global__ void scalar(const float* x, float* y, size_t n) {
    const size_t stride = size_t(blockDim.x) * gridDim.x;
    for (size_t i = size_t(blockIdx.x) * blockDim.x + threadIdx.x;
         i < n; i += stride) {
        y[i] = __fadd_rn(x[i], 1.0f);
    }
}

__global__ void vectorized(const float* x, float* y, size_t n) {
    const size_t thread = size_t(blockIdx.x) * blockDim.x + threadIdx.x;
    const size_t stride = size_t(blockDim.x) * gridDim.x;
    const size_t vectors = n / 4;
    for (size_t i = thread; i < vectors; i += stride) {
        const float4 a = reinterpret_cast<const float4*>(x)[i];
        reinterpret_cast<float4*>(y)[i] = make_float4(
            __fadd_rn(a.x, 1.0f), __fadd_rn(a.y, 1.0f),
            __fadd_rn(a.z, 1.0f), __fadd_rn(a.w, 1.0f));
    }
    if (thread < n % 4) {
        const size_t tail = 4 * vectors + thread;
        y[tail] = __fadd_rn(x[tail], 1.0f);
    }
}
}

extern "C" void solution(const float* x, float* y, size_t n) {
    if (n == 0) return;
    constexpr unsigned threads = 128;
    const bool aligned =
        ((reinterpret_cast<size_t>(x) | reinterpret_cast<size_t>(y)) & 15) == 0;
    const size_t width = aligned ? 4 : 1;
    const size_t tiles = 1 + (n - 1) / (threads * width);
    const unsigned blocks = tiles < 4096 ? static_cast<unsigned>(tiles) : 4096;
    if (aligned) {
        vectorized<<<blocks, threads>>>(x, y, n);
    } else {
        scalar<<<blocks, threads>>>(x, y, n);
    }
    if (const auto status = cudaGetLastError(); status != cudaSuccess) throw status;
}
