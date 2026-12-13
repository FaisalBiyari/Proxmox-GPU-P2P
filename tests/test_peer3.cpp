// SPDX-License-Identifier: MIT
// CPU-only tests of the same numerical oracle and orchestration used by HIP.
#include "../scripts/peer3-core.hpp"
#include <cassert>
#include <memory>
#include <set>

using namespace peer3;

enum class Fault {
    none, no_copy, last_word, prefix, suffix, source, short_read,
    stale_pattern, bad_initialize, invalid_time, cleanup, wrong_mode
};

struct FakePair {
    int a,b;
    std::size_t words;
    Fault fault;
    std::vector<Word> src,dst;
    std::vector<Mode>& executed;
    unsigned& closed;
    Word seed=0;

    FakePair(int aa,int bb,std::size_t w,Fault f,std::vector<Mode>& modes,unsigned& c)
        : a(aa),b(bb),words(w),fault(f),src(total_words(w)),dst(total_words(w)),
          executed(modes),closed(c) {}

    void initialize(Buffer which,Word s,bool poison) {
        seed=s;
        auto& v=which==Buffer::source?src:dst;
        for(std::size_t i=0;i<v.size();++i)
            v[i]=expected_word(i,words,s,which,poison);
        if(fault==Fault::bad_initialize) v[guard_words]^=1;
    }
    void read(Buffer which,std::size_t offset,std::size_t count,Word* out) {
        auto& v=which==Buffer::source?src:dst;
        if(fault==Fault::short_read) --count;
        std::copy_n(v.data()+offset,count,out);
    }
    double transfer(Mode mode) {
        executed.push_back(mode);
        if(fault!=Fault::no_copy && !(fault==Fault::wrong_mode && mode==Mode::load))
            std::copy_n(src.begin()+guard_words,words,dst.begin()+guard_words);
        switch(fault) {
        case Fault::last_word: dst[guard_words+words-1]^=1; break;
        case Fault::prefix: dst[0]^=1; break;
        case Fault::suffix: dst.back()^=1; break;
        case Fault::source: src[guard_words+words/2]^=1; break;
        case Fault::stale_pattern:
            for(std::size_t i=0;i<words;++i)
                dst[guard_words+i]=expected_word(guard_words+i,words,seed-1,Buffer::source,false);
            break;
        default: break;
        }
        return fault==Fault::invalid_time?0.0:0.001;
    }
    void close() {
        require(fault!=Fault::cleanup,"cleanup failed");
        ++closed;
    }
};

struct FakeBackend {
    int n=2;
    bool supported=true;
    Fault fault=Fault::none;
    unsigned opens=0,closed=0;
    std::set<std::pair<int,int>> queried,opened;
    std::vector<Mode> executed;
    int count(){return n;}
    bool wrong_identity=false, drift_after_open=false;
    std::vector<std::string> device_bdfs(){
        std::vector<std::string> bdfs;
        for(int i=0;i<n;++i) bdfs.push_back("0000:0"+std::to_string(i+2)+":00.0");
        if(wrong_identity && !bdfs.empty()) bdfs[0]="0000:09:00.0";
        if(drift_after_open && opens && bdfs.size()>1) std::swap(bdfs[0],bdfs[1]);
        return bdfs;
    }
    bool can_access(int a,int b){queried.emplace(a,b);return supported;}
    std::unique_ptr<FakePair> open(int a,int b,std::size_t w) {
        ++opens;
        opened.emplace(a,b);
        return std::make_unique<FakePair>(a,b,w,fault,executed,closed);
    }
};

template<class F> void rejects(F f,const std::string& needle) {
    try { f(); }
    catch(const std::exception& e) {
        require(std::string(e.what()).find(needle)!=std::string::npos,
                std::string("unexpected error: ")+e.what());
        return;
    }
    throw std::runtime_error("expected rejection: "+needle);
}

Options options(std::initializer_list<const char*> args) {
    std::vector<const char*> v{"peer3"};
    v.insert(v.end(),args.begin(),args.end());
    return parse(static_cast<int>(v.size()),v.data());
}

void cli() {
    assert(options({"--help"}).help);
    auto o=options({"--devices","4","--expected-bdfs","0000:02:00.0,0000:03:00.0,0000:04:00.0,0000:05:00.0","--size-mib","1","--iters","2","--warmup","0"});
    assert(o.devices==4 && o.size_mib==1 && o.iters==2 && o.warmup==0);
    rejects([]{options({});},"--devices");
    rejects([]{options({"--devices","1"});},"--devices");
    rejects([]{options({"--devices","9"});},"out of range");
    rejects([]{options({"--devices","2","--size-mib","0"});},"positive");
    rejects([]{options({"--devices","2","--iters","0"});},"positive");
    rejects([]{options({"--devices","2","--seed","4294967296"});},"out of range");
    rejects([]{options({"--devices","2","--size-mib","1.5"});},"decimal");
    rejects([]{options({"--devices","2","--devices","2"});},"duplicate");
    rejects([]{options({"--devices"});},"missing value");
    rejects([]{options({"--devices","2","--skip","1"});},"unknown option");
}

void pci_identity() {
    assert(canonical_bdf("00000000:AB:1F.7")=="0000:ab:1f.7");
    for(const auto* bad:{"02:00.0","0001ffff:02:00.0","0000:02:20.0",
                         "0000:02:00.8","0000:gg:00.0","0000:02:00.0 "})
        rejects([&]{canonical_bdf(bad);},"PCI");
    rejects([]{parse_bdfs("0000:AB:00.0,00000000:ab:00.0");},"duplicate");
    rejects([]{parse_bdfs("0000:02:00.0,");},"PCI");
    rejects([]{options({"--devices","2"});},"--expected-bdfs");
    rejects([]{options({"--devices","2","--expected-bdfs","0000:02:00.0"});},"--expected-bdfs");
    auto o=options({"--devices","2","--expected-bdfs","0000:02:00.0,0000:03:00.0",
                    "--size-mib","1","--iters","1","--warmup","0"});
    auto reordered=verify_bdfs({"0000:03:00.0","0000:02:00.0"},o);
    assert(reordered.front()=="0000:03:00.0");
    FakeBackend b;
    b.wrong_identity=true;
    std::ostringstream log;
    rejects([&]{run_all(b,o,log,o.expected_bdfs);},"inventory differs");
    assert(b.opens==0 && b.queried.empty());
    b.wrong_identity=false;b.drift_after_open=true;
    rejects([&]{run_all(b,o,log,o.expected_bdfs);},"mapping changed");
    assert(b.opens==1 && b.closed==1);
}

void patterns() {
    constexpr std::size_t words=12345;
    std::set<Word> seeds;
    for(int a=0;a<8;++a) for(int b=0;b<8;++b) if(a!=b)
        for(Mode m:modes) for(unsigned i=0;i<15;++i)
            assert(seeds.insert(trial_seed(0,a,b,m,i)).second);
    std::set<Word> seen;
    for(std::size_t i=guard_words;i<guard_words+words;++i) {
        auto v=expected_word(i,words,123,Buffer::source,false);
        assert(seen.insert(v).second);
        assert(v==expected_word(i,words,123,Buffer::destination,false));
        assert(v!=expected_word(i,words,123,Buffer::destination,true));
        assert(v!=expected_word(i,words,124,Buffer::source,false));
    }
    for(auto i:{std::size_t{0},guard_words-1,guard_words+words,total_words(words)-1}) {
        auto v=expected_word(i,words,123,Buffer::destination,false);
        assert(v==expected_word(i,words,123,Buffer::destination,true));
        assert(v!=expected_word(i,words,123,Buffer::source,false));
    }
}

void good_matrix() {
    FakeBackend b;
    b.n=4;
    auto o=options({"--devices","4","--expected-bdfs","0000:02:00.0,0000:03:00.0,0000:04:00.0,0000:05:00.0","--size-mib","1","--iters","2","--warmup","1"});
    std::ostringstream log;
    auto c=run_all(b,o,log,o.expected_bdfs);
    assert(c.pairs==12 && c.transfers==108 && c.timed==72);
    assert(b.opens==12 && b.closed==12 && b.queried==b.opened);
    for(auto m:modes) assert(std::count(b.executed.begin(),b.executed.end(),m)==36);
}

void preflight() {
    FakeBackend b;
    auto o=options({"--devices","2","--expected-bdfs","0000:02:00.0,0000:03:00.0","--size-mib","1","--iters","1"});
    std::ostringstream log;
    b.n=1;
    rejects([&]{run_all(b,o,log,o.expected_bdfs);},"count");
    assert(b.opens==0);
    b.n=2;b.supported=false;
    rejects([&]{run_all(b,o,log,o.expected_bdfs);},"peer access unavailable");
    assert(b.opens==0);
}

void faults() {
    auto o=options({"--devices","2","--expected-bdfs","0000:02:00.0,0000:03:00.0","--size-mib","1","--iters","1","--warmup","0"});
    for(auto f:{Fault::no_copy,Fault::last_word,Fault::prefix,Fault::suffix,
                Fault::source,Fault::short_read,Fault::stale_pattern,Fault::bad_initialize,
                Fault::invalid_time,Fault::cleanup,Fault::wrong_mode}) {
        FakeBackend b;b.fault=f;
        std::ostringstream log;
        std::string needle="wrong=";
        if(f==Fault::invalid_time) needle="duration";
        if(f==Fault::cleanup) needle="cleanup failed";
        rejects([&]{run_all(b,o,log,o.expected_bdfs);},needle);
        assert(b.opens==1 && b.closed==0);
    }
}

void chunk_tail() {
    // A failure beyond the first host readback chunk must still be caught.
    std::vector<Mode> modes_seen;
    unsigned closed=0;
    FakePair p(0,1,chunk_words+7,Fault::last_word,modes_seen,closed);
    p.initialize(Buffer::source,1,false);
    p.initialize(Buffer::destination,1,true);
    p.transfer(Mode::copy);
    rejects([&]{verify(p,Buffer::destination,p.words,1,false,"tail");},"wrong=1");
}

void timing() {
    assert(throughput(1024*mib,1)==1);
    auto s=summarize({4,2,1,3});
    assert(s.min==1 && s.median==2.5 && s.max==4);
    rejects([]{throughput(1,0);},"duration");
    rejects([]{throughput(1,std::numeric_limits<double>::infinity());},"duration");
    rejects([]{summarize({});},"missing");
}

void cleanup_order_and_failures() {
    // Exercise the production cleanup gate, not a separate mock algorithm.
    for (int failed = -1; failed < 8; ++failed) {
        std::vector<int> calls;
        auto op = [&](int i) { calls.push_back(i); return i != failed; };
        const bool ok = cleanup_pair(false,
            [&]{return op(0);}, [&]{return op(1);},
            [&]{return op(2);}, [&]{return op(3);},
            [&]{return op(4);}, [&]{return op(5);},
            [&]{return op(6);}, [&]{return op(7);});
        assert(ok == (failed == -1));
        const int last = failed < 0 ? 7 : std::max(1, failed);
        assert(calls.size() == static_cast<std::size_t>(last + 1));
        for (int i = 0; i <= last; ++i) assert(calls[i] == i);
    }
    // Even successful drains do not erase an earlier uncertain HIP error.
    std::vector<int> calls;
    assert(!cleanup_pair(true,
        [&]{calls.push_back(0);return true;},
        [&]{calls.push_back(1);return true;},
        [&]{calls.push_back(2);return true;}));
    assert((calls == std::vector<int>{0,1}));
}

int main(int argc,char** argv) {
    if(argc==2 && std::string(argv[1])=="--emit-v2-fixture") {
        // Emit the real shared C++ numerical log using CPU buffers only.
        // Never deploy this test binary as the actual HIP benchmark.
        auto o=options({"--devices","2","--expected-bdfs","0000:02:00.0,0000:03:00.0",
                        "--size-mib","1","--iters","2","--warmup","1"});
        FakeBackend backend;
        std::cout<<"PEER3 EVIDENCE v2\nHIP runtime=1 driver=1\n"
                 <<"GPU 0 pci=0000:02:00.0 name=CPU fixture arch=fixture VRAM_bytes=1\n"
                 <<"GPU 1 pci=0000:03:00.0 name=CPU fixture arch=fixture VRAM_bytes=1\n"
                 <<"CONFIG devices=2 size_MiB=1 warmup=1 iters=2 seed="<<o.seed
                 <<" timing=host_enqueue_to_stream_completion verification=full_owner_local_CPU_readback\n";
        const auto c=run_all(backend,o,std::cout,o.expected_bdfs);
        std::cout<<"PEER3: PASS pairs="<<c.pairs<<" verified_transfers="<<c.transfers
                 <<" timed_transfers="<<c.timed<<" wrong=0\n";
        return 0;
    }
    require(argc==1,"unexpected CPU fixture argument");
    cli();pci_identity();patterns();good_matrix();preflight();faults();chunk_tail();timing();cleanup_order_and_failures();
    std::cout<<"PEER3 CPU CONTRACT: PASS (9 test groups, 11 transfer fault modes, 9 cleanup refusal cases, PCI identity mismatch/drift refusal)\n";
}
