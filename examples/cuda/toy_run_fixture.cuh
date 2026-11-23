// Run-only adapter, flattened by h20_pair.py compose with pair_cuda.cuh.
#include <stddef.h>

namespace toy_run {
__global__ void plus_one(const float* x, float* y, size_t n) {
    const size_t stride = size_t(blockDim.x) * gridDim.x;
    for (size_t i = size_t(blockIdx.x) * blockDim.x + threadIdx.x;
         i < n; i += stride) {
        y[i] = __fadd_rn(x[i], 1.0f);
    }
}

void launch_plus_one(const float* x, float* y, size_t n, unsigned threads) {
    if (n == 0) return;
    const size_t tiles = 1 + (n - 1) / threads;
    const unsigned blocks = tiles < 4096 ? static_cast<unsigned>(tiles) : 4096;
    plus_one<<<blocks, threads>>>(x, y, n);
}

struct Fixture {
    static constexpr size_t n = 4096;
    static constexpr size_t bytes = n * sizeof(float);
    float host_input[n]{};
    float result[n]{};
    float* input = nullptr;
    float* reference = nullptr;
    float* candidate = nullptr;

    ~Fixture() {
        if (input) cudaFree(input);
        if (reference) cudaFree(reference);
        if (candidate) cudaFree(candidate);
    }

    bool allocate() {
        return h20pair::ok(cudaMalloc(&input, bytes), "allocate_input") &&
               h20pair::ok(cudaMalloc(&reference, bytes), "allocate_reference") &&
               h20pair::ok(cudaMalloc(&candidate, bytes), "allocate_candidate");
    }

    const char* label(int) const { return "4096"; }

    cudaError_t setup(int, int scenario) {
        for (size_t i = 0; i < n; ++i) {
            host_input[i] = (int((i + unsigned(scenario) * 23) % 127) - 63) * 0.125f;
        }
        return cudaMemcpy(input, host_input, bytes, cudaMemcpyHostToDevice);
    }

    cudaError_t reset_output(int) {
        return cudaMemsetAsync(candidate, 0xff, bytes);
    }

    cudaError_t launch(int, int mode, bool for_reference) {
        launch_plus_one(input, for_reference ? reference : candidate, n, mode == 0 ? 128 : 256);
        return cudaGetLastError();
    }

    h20pair::Check compare(int) {
        unsigned long long failures = 0;
        float max_abs = 0;
        const float* buffers[] = {reference, candidate};
        for (const float* buffer : buffers) {
            const cudaError_t status = cudaMemcpy(result, buffer, bytes, cudaMemcpyDeviceToHost);
            if (status != cudaSuccess) return {status, failures, max_abs};
            for (size_t i = 0; i < n; ++i) {
                const float expected = host_input[i] + 1.0f;
                if (result[i] != expected) {
                    ++failures;
                    const float error = fabsf(result[i] - expected);
                    if (error > max_abs) max_abs = error;
                }
            }
        }
        return {cudaSuccess, failures, max_abs};
    }
};

bool diagnose() {
    Fixture fixture;
    return fixture.allocate() && h20pair::run(fixture, 1, 2, 2);
}
}  // namespace toy_run

extern "C" void solution(const float* x, float* y, size_t n) {
    static const bool diagnostic_ok = toy_run::diagnose();
    static_cast<void>(diagnostic_ok);
    toy_run::launch_plus_one(x, y, n, 128);
}
