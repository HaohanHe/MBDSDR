// SPDX-License-Identifier: MIT
#include "heap_probe.h"

#include <atomic>
#include <cstdio>
#include <cstdlib>
#include <new>
#include <chrono>

#ifdef _WIN32
#  ifndef NOMINMAX
#    define NOMINMAX
#  endif
#  include <windows.h>
#  include <psapi.h>
#elif defined(__APPLE__)
// macOS 没有 glibc 的 malloc.h/mallinfo2/malloc_trim，也没有 /proc；
// 常驻内存走 Mach task_info(MACH_TASK_BASIC_INFO)。
#  include <mach/mach.h>
#  include <unistd.h>
#else
#  include <unistd.h>
#  include <malloc.h>
#endif

#include <QTimer>
#include <QCoreApplication>

namespace mbdsdr {
namespace probe {
namespace {

std::atomic<long long> g_live{0};
std::atomic<long long> g_total{0};
bool g_printerInstalled = false;

#ifdef _WIN32
// Resident set in KB via the documented process-memory counters (there is no
// /proc on Windows). Returns 0 if the query fails (honest).
long residentKb() {
    PROCESS_MEMORY_COUNTERS pmc{};
    pmc.cb = sizeof(pmc);
    if (!::GetProcessMemoryInfo(::GetCurrentProcess(), &pmc, sizeof(pmc)))
        return 0;
    return static_cast<long>(pmc.WorkingSetSize / 1024);
}
#elif defined(__APPLE__)
long residentKb() {
    mach_task_basic_info info{};
    mach_msg_type_number_t count = MACH_TASK_BASIC_INFO_COUNT;
    if (::task_info(mach_task_self(), MACH_TASK_BASIC_INFO,
                    reinterpret_cast<task_info_t>(&info), &count) != KERN_SUCCESS)
        return 0;
    return static_cast<long>(info.resident_size / 1024);
}
#else
long residentKb() {
    long rssPages = 0;
    if (FILE* f = std::fopen("/proc/self/statm", "r")) {
        std::fscanf(f, "%*ld %ld", &rssPages);
        std::fclose(f);
    }
    return rssPages * (long)(::sysconf(_SC_PAGESIZE) / 1024);
}
#endif

} // namespace

long long liveAllocations()  { return g_live.load(std::memory_order_relaxed); }
long long totalAllocations() { return g_total.load(std::memory_order_relaxed); }

void installPrinter() {
    if (g_printerInstalled) return;
    g_printerInstalled = true;
#if defined(_WIN32) || defined(__APPLE__)
    const bool doTrim = false;   // no glibc malloc_trim on Windows/macOS
#else
    const bool doTrim = qgetenv("MBDSDR_HEAP_TRIM") == "1";
#endif
    auto* t = new QTimer();
    const auto t0 = std::chrono::steady_clock::now();
    QObject::connect(t, &QTimer::timeout, [t0, doTrim]() {
#if !defined(_WIN32) && !defined(__APPLE__)
        if (doTrim) ::malloc_trim(0);
#endif
        const long rssKb = residentKb();
        const double sec =
            std::chrono::duration<double>(std::chrono::steady_clock::now() - t0)
                .count();
#if defined(_WIN32) || defined(__APPLE__)
        // No glibc arena/mmap split on Windows/macOS: report counters + RSS only.
        std::fprintf(stderr,
                     "[heapprobe] t=%.0f live=%lld total=%lld rss_kb=%ld%s\n",
                     sec,
                     g_live.load(std::memory_order_relaxed),
                     g_total.load(std::memory_order_relaxed),
                     rssKb,
                     doTrim ? " trim=1" : "");
#else
        // glibc arena split: arena = sbrk heap bytes, hblkhd = mmap bytes.
        struct mallinfo2 mi = ::mallinfo2();
        std::fprintf(stderr,
                     "[heapprobe] t=%.0f live=%lld total=%lld rss_kb=%ld "
                     "arena_kb=%ld mmap_kb=%ld%s\n",
                     sec,
                     g_live.load(std::memory_order_relaxed),
                     g_total.load(std::memory_order_relaxed),
                     rssKb,
                     (long)(mi.arena / 1024),
                     (long)(mi.hblkhd / 1024),
                     doTrim ? " trim=1" : "");
#endif
        std::fflush(stderr);
    });
    t->start(10000);   // every 10 s
}
} // namespace probe
} // namespace mbdsdr

// ---- Global allocator override (count-only; malloc/free underneath) --------
// Routed through std::malloc/std::free so behaviour matches the default
// allocator. Relaxed atomics only -- no ordering needed for a counter. This is
// portable across POSIX and Windows.

void* operator new(std::size_t n) {
    mbdsdr::probe::g_total.fetch_add(1, std::memory_order_relaxed);
    mbdsdr::probe::g_live.fetch_add(1, std::memory_order_relaxed);
    if (void* p = std::malloc(n ? n : 1)) return p;
    throw std::bad_alloc();
}
void operator delete(void* p) noexcept {
    if (p) mbdsdr::probe::g_live.fetch_sub(1, std::memory_order_relaxed);
    std::free(p);
}
void operator delete(void* p, std::size_t) noexcept {
    if (p) mbdsdr::probe::g_live.fetch_sub(1, std::memory_order_relaxed);
    std::free(p);
}
void* operator new[](std::size_t n) { return operator new(n); }
void operator delete[](void* p) noexcept { operator delete(p); }
void operator delete[](void* p, std::size_t) noexcept { operator delete(p); }
