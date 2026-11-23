// Flatten with h20_pair.py compose before loading into the contest editor.
#include <cuda_runtime.h>
#include <cstdio>

namespace h20pair {
struct Check {
    cudaError_t status;
    unsigned long long failure;
    float max_abs;
};

struct Events {
    cudaEvent_t start=nullptr;
    cudaEvent_t stop=nullptr;
    ~Events() {
        if(start) cudaEventDestroy(start);
        if(stop) cudaEventDestroy(stop);
    }
};

inline bool ok(cudaError_t status,const char* operation) {
    if(status==cudaSuccess) return true;
    std::printf("H20_ERROR operation=%s cuda=%s\n",operation,cudaGetErrorString(status));
    return false;
}

// Fixture owns inputs, outputs and oracle. Its setup establishes one scenario
// for all routes. launch writes to the reference or candidate buffer, and
// compare checks the full completed candidate against the reference.
template<class Fixture>
bool run(Fixture& fixture,int cases,int arms,int scenarios,int rounds=7) {
    if(cases<1||arms<2||scenarios<1||rounds<2) {
        std::printf("H20_ERROR operation=validate_pair_configuration\n");
        return false;
    }
    int device;
    cudaDeviceProp properties{};
    if(!ok(cudaGetDevice(&device),"get_device") ||
       !ok(cudaGetDeviceProperties(&properties,device),"get_device_properties")) return false;
    std::printf("H20_DEVICE name=%s sm=%d%d\n",properties.name,properties.major,properties.minor);
    Events events;
    if(!ok(cudaEventCreate(&events.start),"create_start") ||
       !ok(cudaEventCreate(&events.stop),"create_stop")) return false;
    for(int problem=0;problem<cases;++problem) {
        const char* label=fixture.label(problem);
        for(int scenario=0;scenario<scenarios;++scenario) {
            if(!ok(fixture.setup(problem,scenario),"setup") ||
               !ok(fixture.launch(problem,0,true),"reference")) return false;
            for(int mode=1;mode<arms;++mode) {
                if(!ok(fixture.reset_output(problem),"reset_output") ||
                   !ok(fixture.launch(problem,mode,false),"candidate")) return false;
                const Check checked=fixture.compare(problem);
                if(!ok(checked.status,"compare")) return false;
                std::printf("H20_CHECK case=%s scenario=%d mode=%d failure=%llu max_abs=%g\n",
                            label,scenario,mode,checked.failure,checked.max_abs);
                if(checked.failure) return false;
            }
        }
        if(!ok(fixture.setup(problem,0),"setup_timing")) return false;
        for(int mode=0;mode<arms;++mode)
            if(!ok(fixture.launch(problem,mode,false),"warmup")) return false;
        if(!ok(cudaStreamSynchronize(0),"sync_input")) return false;
        for(int rep=0;rep<rounds;++rep) for(int order=0;order<arms;++order) {
            const int mode=(rep+order)%arms;
            float elapsed=0.f;
            if(!ok(cudaEventRecord(events.start,0),"record_start") ||
               !ok(fixture.launch(problem,mode,false),"timed_launch") ||
               !ok(cudaEventRecord(events.stop,0),"record_stop") ||
               !ok(cudaEventSynchronize(events.stop),"sync_stop") ||
               !ok(cudaEventElapsedTime(&elapsed,events.start,events.stop),"elapsed")) return false;
            std::printf("H20_PAIR case=%s rep=%d mode=%d ms=%.6f\n",label,rep,mode,elapsed);
        }
        std::printf("H20_PAIR_COMPLETE case=%s\n",label);
    }
    std::printf("H20_COMPLETE\n");
    return true;
}
}  // namespace h20pair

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
