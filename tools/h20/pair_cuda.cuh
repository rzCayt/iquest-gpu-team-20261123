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
