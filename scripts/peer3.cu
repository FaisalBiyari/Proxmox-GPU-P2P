// SPDX-License-Identifier: MIT
// Raw HIP P2P validation. Build: hipcc -std=c++17 -O2 peer3.cu -o peer3
#include <hip/hip_runtime.h>
#include "peer3-core.hpp"

#include <chrono>
#include <cstdio>
#include <memory>

namespace {
using namespace peer3;

void check(hipError_t status, const char* operation) {
    if (status != hipSuccess)
        throw std::runtime_error(std::string(operation) + ": " + hipGetErrorString(status));
}
#define HIP_CHECK(call) check((call), #call)

__global__ void initialize_words(Word* p, std::size_t total, std::size_t words,
                                 Word seed, Buffer buffer, bool poison) {
    for (std::size_t i = std::size_t(blockIdx.x)*blockDim.x + threadIdx.x;
         i < total; i += std::size_t(gridDim.x)*blockDim.x)
        p[i] = expected_word(i, words, seed, buffer, poison);
}

// The same kernel is used with different execution devices. The store
// case loads local source memory and writes remote destination memory;
// the load case reads remote source memory and writes local destination.
__global__ void copy_words(Word* dst, const Word* src, std::size_t words) {
    for (std::size_t i = std::size_t(blockIdx.x)*blockDim.x + threadIdx.x;
         i < words; i += std::size_t(gridDim.x)*blockDim.x)
        dst[i] = src[i];
}

constexpr unsigned threads = 256;
unsigned blocks(std::size_t words) {
    return static_cast<unsigned>(std::min<std::size_t>((words+threads-1)/threads, 4096));
}

// Every allocation/stream is owned by exactly one GPU. Explicit cleanup
// errors propagate. Once cleanup fails, never retry destructive operations.
class HipPair {
    int a_, b_;
    std::size_t words_, total_;
    Word *src_ = nullptr, *dst_ = nullptr;
    hipStream_t sa_ = nullptr, sb_ = nullptr;
    bool enabled_ab_ = false, enabled_ba_ = false;
    bool runtime_uncertain_ = false;
    bool cleanup_attempted_ = false, cleanup_complete_ = false;

    void check_operation(hipError_t status, const char* operation) {
        if (status != hipSuccess) runtime_uncertain_ = true;
        check(status, operation);
    }
#define HIP_PAIR_CHECK(call) check_operation((call), #call)

    void enable(int a, int b, bool& owned) {
        HIP_PAIR_CHECK(hipSetDevice(a));
        auto rc = hipDeviceEnablePeerAccess(b,0);
        if (rc == hipErrorPeerAccessAlreadyEnabled) {
            // Do not disable an existing mapping we did not create.
            (void)hipGetLastError();
            return;
        }
        check_operation(rc, "hipDeviceEnablePeerAccess");
        owned = true;
    }

    void release(bool strict) {
        if (cleanup_attempted_) {
            if (strict && !cleanup_complete_)
                throw std::runtime_error("cleanup failed previously; no retry");
            return;
        }
        cleanup_attempted_ = true; // sticky even if a callback throws
        std::string first = runtime_uncertain_ ?
            "earlier HIP operation failed; completion uncertain" : "";
        auto attempt = [&](int device, auto op, const char* label) {
            auto rc = hipSetDevice(device);
            if (rc == hipSuccess) rc = op();
            if (rc != hipSuccess && first.empty())
                first = std::string(label) + ": " + hipGetErrorString(rc);
            return rc == hipSuccess;
        };
        // Either stream may reference both allocations. An unsuccessful
        // drain (or earlier uncertain operation) forbids every destructive
        // callback. Stop at the first destructive failure; do not retry it
        // in the destructor or continue with an ambiguous runtime state.
        cleanup_complete_ = cleanup_pair(runtime_uncertain_,
            [&]{return !sa_ || attempt(a_, [&]{return hipStreamSynchronize(sa_);}, "source stream drain");},
            [&]{return !sb_ || attempt(b_, [&]{return hipStreamSynchronize(sb_);}, "destination stream drain");},
            [&]{return !src_ || attempt(a_, [&]{auto r=hipFree(src_); if(r==hipSuccess) src_=nullptr; return r;}, "source free");},
            [&]{return !dst_ || attempt(b_, [&]{auto r=hipFree(dst_); if(r==hipSuccess) dst_=nullptr; return r;}, "destination free");},
            [&]{return !sa_ || attempt(a_, [&]{auto r=hipStreamDestroy(sa_); if(r==hipSuccess) sa_=nullptr; return r;}, "source stream destroy");},
            [&]{return !sb_ || attempt(b_, [&]{auto r=hipStreamDestroy(sb_); if(r==hipSuccess) sb_=nullptr; return r;}, "destination stream destroy");},
            [&]{return !enabled_ab_ || attempt(a_, [&]{auto r=hipDeviceDisablePeerAccess(b_); if(r==hipSuccess) enabled_ab_=false; return r;}, "disable A->B");},
            [&]{return !enabled_ba_ || attempt(b_, [&]{auto r=hipDeviceDisablePeerAccess(a_); if(r==hipSuccess) enabled_ba_=false; return r;}, "disable B->A");});
        if (!cleanup_complete_) {
            const auto reason = "cleanup failed: " + first + "; abandoned remaining resources; no retry";
            if (strict) throw std::runtime_error(reason);
            std::fprintf(stderr, "%s\n", reason.c_str());
        }
    }

public:
    HipPair(int a, int b, std::size_t words)
        : a_(a), b_(b), words_(words), total_(total_words(words)) {
        try {
            enable(a_,b_,enabled_ab_);
            enable(b_,a_,enabled_ba_);
            HIP_PAIR_CHECK(hipSetDevice(a_));
            hipStream_t stream = nullptr;
            Word* allocation = nullptr;
            HIP_PAIR_CHECK(hipStreamCreateWithFlags(&stream,hipStreamNonBlocking));
            sa_ = stream;
            HIP_PAIR_CHECK(hipMalloc(reinterpret_cast<void**>(&allocation),total_*sizeof(Word)));
            src_ = allocation;
            HIP_PAIR_CHECK(hipSetDevice(b_));
            stream = nullptr;
            allocation = nullptr;
            HIP_PAIR_CHECK(hipStreamCreateWithFlags(&stream,hipStreamNonBlocking));
            sb_ = stream;
            HIP_PAIR_CHECK(hipMalloc(reinterpret_cast<void**>(&allocation),total_*sizeof(Word)));
            dst_ = allocation;
        } catch (...) {
            // Preserve the original exception even if cleanup itself throws.
            try { release(false); }
            catch (...) { std::fprintf(stderr,"cleanup failed during construction\n"); }
            throw;
        }
    }
    HipPair(const HipPair&) = delete;
    HipPair& operator=(const HipPair&) = delete;
    ~HipPair() noexcept {
        try { release(false); }
        catch (...) { std::fprintf(stderr,"cleanup failed during exception handling\n"); }
    }
    void close() { release(true); }

    void initialize(Buffer buffer, Word seed, bool poison) {
        const bool source = buffer == Buffer::source;
        const auto stream = source ? sa_ : sb_;
        HIP_PAIR_CHECK(hipSetDevice(source ? a_ : b_));
        hipLaunchKernelGGL(initialize_words,dim3(blocks(total_)),dim3(threads),0,stream,
                           source ? src_ : dst_,total_,words_,seed,buffer,poison);
        HIP_PAIR_CHECK(hipGetLastError());
        HIP_PAIR_CHECK(hipStreamSynchronize(stream));
    }

    void read(Buffer buffer, std::size_t offset, std::size_t count, Word* out) {
        const bool source = buffer == Buffer::source;
        require(offset <= total_ && count <= total_-offset,"read outside allocation");
        HIP_PAIR_CHECK(hipSetDevice(source ? a_ : b_));
        HIP_PAIR_CHECK(hipMemcpy(out,(source ? src_ : dst_)+offset,count*sizeof(Word),
                            hipMemcpyDeviceToHost));
    }

    double transfer(Mode mode) {
        Word* dst = dst_+guard_words;
        const Word* src = src_+guard_words;
        const bool load = mode == Mode::load;
        const auto stream = load ? sb_ : sa_;
        HIP_PAIR_CHECK(hipSetDevice(load ? b_ : a_));
        HIP_PAIR_CHECK(hipStreamSynchronize(stream));
        // Wall-clock enqueue + completion, not kernel-only time. All fills
        // and full host readbacks are outside this measured interval.
        const auto start = std::chrono::steady_clock::now();
        if (mode == Mode::copy) {
            HIP_PAIR_CHECK(hipMemcpyPeerAsync(dst,b_,src,a_,words_*sizeof(Word),stream));
        } else {
            hipLaunchKernelGGL(copy_words,dim3(blocks(words_)),dim3(threads),0,stream,
                               dst,src,words_);
            HIP_PAIR_CHECK(hipGetLastError());
        }
        HIP_PAIR_CHECK(hipStreamSynchronize(stream));
        const auto end = std::chrono::steady_clock::now();
        return std::chrono::duration<double>(end-start).count();
    }
};
#undef HIP_PAIR_CHECK

struct HipBackend {
    int count() {
        int n = 0;
        HIP_CHECK(hipGetDeviceCount(&n));
        return n;
    }
    std::vector<std::string> device_bdfs() {
        const int n = count();
        require(n >= 2 && n <= 8, "visible GPU count outside supported range");
        std::vector<std::string> result;
        for (int i=0; i<n; ++i) {
            char bdf[32]{};
            HIP_CHECK(hipDeviceGetPCIBusId(bdf,sizeof(bdf),i));
            const auto end = std::find(bdf,bdf+sizeof(bdf),'\0');
            require(end != bdf+sizeof(bdf), "unterminated HIP PCI identity");
            result.push_back(canonical_bdf(std::string(bdf,end)));
        }
        return result;
    }
    bool can_access(int a,int b) {
        int supported = 0;
        HIP_CHECK(hipDeviceCanAccessPeer(&supported,a,b));
        return supported == 1;
    }
    std::unique_ptr<HipPair> open(int a,int b,std::size_t words) {
        return std::make_unique<HipPair>(a,b,words);
    }
};

template<std::size_t N>
std::string printable_property(const char (&value)[N]) {
    const auto end = std::find(value,value+N,'\0');
    require(end != value+N && end != value, "missing or unterminated HIP property");
    require(std::all_of(value,end,[](char c){return c>=32 && c<=126;}),
            "nonprintable HIP device property");
    return std::string(value,end);
}

void report_devices(const std::vector<std::string>& bdfs) {
    int runtime=0, driver=0;
    HIP_CHECK(hipRuntimeGetVersion(&runtime));
    HIP_CHECK(hipDriverGetVersion(&driver));
    require(runtime>0 && driver>0, "invalid HIP version evidence");
    std::cout << "PEER3 EVIDENCE v2\n"
              << "HIP runtime=" << runtime << " driver=" << driver << '\n';
    for(std::size_t i=0;i<bdfs.size();++i) {
        hipDeviceProp_t prop{};
        HIP_CHECK(hipGetDeviceProperties(&prop,static_cast<int>(i)));
        std::cout << "GPU " << i << " pci=" << bdfs[i] << " name=" << printable_property(prop.name)
                  << " arch=" << printable_property(prop.gcnArchName) << " VRAM_bytes=" << prop.totalGlobalMem << '\n';
    }
}

} // namespace

int main(int argc,char** argv) {
    try {
        const auto o=peer3::parse(argc,argv);
        if(o.help) { peer3::usage(std::cout); return 0; }
        HipBackend backend;
        const int n=backend.count();
        peer3::require(n==static_cast<int>(o.devices),"visible GPU count differs from expected count");
        const auto initial=peer3::verify_bdfs(backend.device_bdfs(),o);
        report_devices(initial);
        std::cout << "CONFIG devices=" << n << " size_MiB=" << o.size_mib
                  << " warmup=" << o.warmup << " iters=" << o.iters
                  << " seed=" << o.seed << " timing=host_enqueue_to_stream_completion"
                  << " verification=full_owner_local_CPU_readback\n" << std::flush;
        const auto counts=peer3::run_all(backend,o,std::cout,initial);
        std::cout << "PEER3: PASS pairs=" << counts.pairs
                  << " verified_transfers=" << counts.transfers
                  << " timed_transfers=" << counts.timed << " wrong=0\n" << std::flush;
        return 0;
    } catch(const std::exception& e) {
        std::fprintf(stderr,"PEER3: FAIL: %s\n",e.what());
        return 1;
    }
}
