/* File-backed jemalloc extents for the lifetime of one Studio CLI process.
 * Studio retains millions of moves during G-code generation. These pages can
 * be reclaimed by the kernel under the Docker memory limit, even without swap.
 * The web server, printer transport and X server keep their normal allocators.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <jemalloc/jemalloc.h>
#include <linux/magic.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <sys/statfs.h>
#include <sys/statvfs.h>
#include <unistd.h>

#define MIB ((size_t)1024 * 1024)
#define ANON_BUDGET (512 * MIB)

static int directory;
static extent_hooks_t *original, hooks;
static atomic_size_t reserved;

static void *scratch_extent(size_t size, size_t alignment)
{
    /* No filename or open handle survives cancellation, even on SIGKILL.
     * Reserve space before touching a shared mapping to avoid a late SIGBUS
     * on a full disk. Leave headroom for the print file and the host. */
    int fd = openat(directory, ".", O_RDWR | O_TMPFILE | O_CLOEXEC, 0600);
    if (fd < 0)
        return NULL;
    struct statvfs fs;
    void *base = MAP_FAILED;
    const size_t length = size + alignment;
    if (length > size && length <= INT64_MAX && fstatvfs(fd, &fs) == 0 && fs.f_frsize &&
        fs.f_bavail > ((uint64_t)length + 1024 * MIB) / fs.f_frsize &&
        fallocate(fd, 0, 0, length) == 0)
        base = mmap(NULL, length, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    close(fd);
    if (base == MAP_FAILED)
        return NULL;

    /* jemalloc can request greater than page alignment. Trim only pages
     * belonging to the new mapping. Never replace a live address range. */
    size_t prefix = (-(uintptr_t)base) & (alignment - 1);
    char *result = (char *)base + prefix;
    if (prefix)
        munmap(base, prefix);
    munmap(result + size, alignment - prefix);
    return result;
}

static void *allocate(extent_hooks_t *unused, void *addr, size_t size, size_t alignment,
                      bool *zero, bool *commit, unsigned arena)
{
    (void)unused;
    /* Retained arenas reuse these extents for small allocations as well.
     * Keep startup and ordinary small plates entirely in anonymous memory. */
    size_t previous = atomic_fetch_add_explicit(&reserved, size, memory_order_relaxed);
    if (size >= MIB && (size >= ANON_BUDGET || previous >= ANON_BUDGET - size)) {
        if (addr)
            return NULL;  /* retry without in-place growth */
        int saved = errno;
        void *extent = scratch_extent(size, alignment);
        errno = saved;
        if (extent) {
            *zero = *commit = true;
            return extent;
        }
    }
    return original->alloc(original, addr, size, alignment, zero, commit, arena);
}

__attribute__((constructor))
static void enable_scratch(void)
{
    const char *path = getenv("FJORD3D_SLICE_SCRATCH");
    if (!path || !*path)
        return;
    directory = open(path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (directory < 0)
        return;

    /* A RAM disk would charge the entire reservation to the same cgroup. */
    struct statfs fs;
    size_t length = sizeof(original);
    if (fstatfs(directory, &fs) || fs.f_type == TMPFS_MAGIC || fs.f_type == RAMFS_MAGIC ||
        mallctl("arena.0.extent_hooks", &original, &length, NULL, 0)) {
        close(directory);
        return;
    }
    hooks = *original;
    hooks.alloc = allocate;
    /* Never merge different backing files or assume MADV_DONTNEED would
     * zero shared pages. Leave reuse and zero filling to jemalloc. */
    hooks.merge = NULL;
    hooks.decommit = NULL;
    hooks.purge_lazy = NULL;
    hooks.purge_forced = NULL;
    extent_hooks_t *replacement = &hooks;
    if (mallctl("arena.0.extent_hooks", NULL, NULL, &replacement, sizeof(replacement)))
        close(directory);
}
