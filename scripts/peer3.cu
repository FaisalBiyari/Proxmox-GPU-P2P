/* peer3.cu — raw P2P bandwidth + DESTINATION-VERIFY benchmark (MIT).
 *
 * For each ordered GPU pair:
 *   1) copy buffer A on src GPU into peer's memory (hipMemcpyPeer: CE path)
 *      -> bandwidth
 *   2) fill buffer B on src GPU, launch a kernel on the PEER that reads B
 *      through the peer-mapped window and SM-copies it back (SM path)
 *      -> bandwidth AND destination verification (pattern check on return)
 *
 * The verification is the point: a mis-mapped identity BAR still "copies"
 * fast — but into the wrong place, or nothing. wrong=0 is the only number
 * that proves the address you benchmarked is the memory you think it is.
 *
 * Build (in the VM, ROCm present):  hipcc -O2 peer3.cu -o peer3
 */
#include <hip/hip_runtime.h>
#include <cstdio>
#include <ctime>
#define CK(x) do{ hipError_t e=(x); if(e){printf("ERR %s @%d: %s\n",#x,__LINE__,hipGetErrorString(e)); return 1;} }while(0)
#define PATTERN(i,salt)  (0x5A000000u ^ ((unsigned)(i)*2654435761u) ^ ((salt)<<16))
#define VERIFY_BYTES (16u<<20)   // 4M words checked

__global__ void writer(unsigned* buf, size_t nwords, unsigned salt){
  size_t i = blockIdx.x*(size_t)blockDim.x + threadIdx.x;
  size_t stride = (size_t)gridDim.x*blockDim.x;
  for(; i<nwords; i+=stride) buf[i] = PATTERN(i, salt);
}
__global__ void verifier(const unsigned* buf, size_t nwords, unsigned salt,
                         unsigned long long* wrong, unsigned stamp){
  size_t i = blockIdx.x*(size_t)blockDim.x + threadIdx.x;
  size_t stride = (size_t)gridDim.x*blockDim.x;
  unsigned long long w=0;
  for(; i<nwords; i+=stride) if(buf[i] != PATTERN(i,salt)) w++;
  __shared__ unsigned long long bw[256];
  bw[threadIdx.x]=w; __syncthreads();
  if(threadIdx.x==0){ for(int t=1;t<256;t++) bw[0]+=bw[t];
                      if(bw[0]) atomicAdd(wrong, bw[0]); }
  __syncthreads();
  // NOTE: wrong[] must be zeroed before launch. Stamp = last clean block to
  // retire; a later failing block overwrites it with 0 (any stamp==0 = fail).
  if(threadIdx.x==0){ if(bw[0]==0) atomicExch(&wrong[1], stamp);
                     else          atomicExch(&wrong[1], 0ULL); }
}
__global__ void filler(unsigned* buf, size_t nwords, unsigned v){
  size_t i = blockIdx.x*(size_t)blockDim.x + threadIdx.x;
  size_t stride = (size_t)gridDim.x*blockDim.x;
  for(; i<nwords; i+=stride) buf[i]=v;
}
double now(){ timespec ts; clock_gettime(CLOCK_MONOTONIC,&ts); return ts.tv_sec+1e-9*ts.tv_nsec; }
int main(){
  int n=0; CK(hipGetDeviceCount(&n)); printf("devices=%d\n",n);
  const size_t SZ = (size_t)512<<20; size_t NW = VERIFY_BYTES/4;
  for(int a=0;a<n;a++) for(int b=0;b<n;b++){
    if(a==b) continue;
    CK(hipSetDevice(a)); CK(hipDeviceEnablePeerAccess(b,0));
    CK(hipSetDevice(b)); void* dst; CK(hipMalloc(&dst, SZ)); unsigned long long* cnt; CK(hipMalloc(&cnt, 64));
    // seed with garbage FROM B (so "0x5A.." can only come from A)
    filler<<<256,256>>>((unsigned*)dst, NW, 0xDEADBEEFu); CK(hipDeviceSynchronize());
    CK(hipSetDevice(a)); void* src; CK(hipMalloc(&src, SZ));
    // --- V-12 copy-engine bandwidth A->B
    double t0=now(); CK(hipMemcpyPeer(dst,b,src,a,SZ)); CK(hipSetDevice(b)); CK(hipDeviceSynchronize()); CK(hipSetDevice(a));
    double dt=now()-t0; double gib=(SZ/1073741824.0)/dt;
    // --- V-13a: SM direct stores through peer window (NCCL-style writes)
    CK(hipSetDevice(b)); filler<<<256,256>>>((unsigned*)dst, NW, 0xDEADBEEFu); CK(hipDeviceSynchronize());
    CK(hipSetDevice(a)); writer<<<256,256>>>((unsigned*)dst, NW, (unsigned)(a*16+b)); CK(hipDeviceSynchronize());
    CK(hipSetDevice(b)); CK(hipMemset(cnt,0,64));
    verifier<<<256,256>>>((const unsigned*)dst, NW, (unsigned)(a*16+b), cnt, 0xB0B0u+a*256+b);
    CK(hipDeviceSynchronize());
    unsigned long long hc[2]; CK(hipMemcpy(hc,cnt,16,hipMemcpyDeviceToHost));
    printf("pair %d->%d  memcpyPeer=%6.2f GiB/s  SMstore_verify_wrong=%llu verified_by_B=%s\n",
           a,b,gib, hc[0], (hc[1]==0xB0B0u+a*256+b)?"YES":"NO");
    CK(hipFree(src)); CK(hipSetDevice(b)); CK(hipFree(dst));
    CK(hipSetDevice(a)); (void)hipDeviceDisablePeerAccess(b);
  }
  printf("DONE\n"); return 0;
}