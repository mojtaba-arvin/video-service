#define _GNU_SOURCE
#include <errno.h>
#include <linux/sched.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/syscall.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

/*
 * Launch the target directly into an existing cgroup v2 using clone3's
 * CLONE_INTO_CGROUP. There is deliberately no fork-then-write-cgroup.procs
 * fallback: if the kernel cannot provide atomic admission, execution fails.
 */
static void report_admission(int descriptor, const char *status) {
    const char *cursor = status;
    size_t remaining = strlen(status);

    while (remaining > 0) {
        ssize_t written = write(descriptor, cursor, remaining);
        if (written < 0 && errno == EINTR) {
            continue;
        }
        if (written <= 0) {
            break;
        }
        cursor += (size_t)written;
        remaining -= (size_t)written;
    }
    (void)close(descriptor);
}

int main(int argc, char **argv) {
    char *end = NULL;
    long cgroup_fd;
    long admission_fd = -1;
    int command_index;
    struct clone_args args;
    pid_t child;
    int status;

    if (argc >= 5 && strcmp(argv[3], "--") == 0) {
        errno = 0;
        admission_fd = strtol(argv[2], &end, 10);
        if (errno != 0 || end == argv[2] || *end != '\0' ||
            admission_fd < 0 || admission_fd > INT32_MAX) {
            (void)fprintf(stderr, "video-cgroup-exec: invalid admission descriptor\n");
            return 125;
        }
        command_index = 4;
    } else if (argc >= 4 && strcmp(argv[2], "--") == 0) {
        /* Backward-compatible mode for the existing Python worker caller. */
        command_index = 3;
    } else {
        (void)fprintf(stderr, "video-cgroup-exec: invalid arguments\n");
        return 125;
    }

    if (argv[command_index][0] != '/') {
        if (admission_fd >= 0) {
            report_admission((int)admission_fd, "REJECTED\n");
        }
        (void)fprintf(stderr, "video-cgroup-exec: command path must be absolute\n");
        return 125;
    }

    errno = 0;
    cgroup_fd = strtol(argv[1], &end, 10);
    if (errno != 0 || end == argv[1] || *end != '\0' ||
        cgroup_fd < 0 || cgroup_fd > INT32_MAX) {
        if (admission_fd >= 0) {
            report_admission((int)admission_fd, "REJECTED\n");
        }
        (void)fprintf(stderr, "video-cgroup-exec: invalid cgroup descriptor\n");
        return 125;
    }

    memset(&args, 0, sizeof(args));
    args.flags = CLONE_INTO_CGROUP;
    args.exit_signal = SIGCHLD;
    args.cgroup = (uint64_t)cgroup_fd;

    child = (pid_t)syscall(SYS_clone3, &args, sizeof(args));
    if (child < 0) {
        if (admission_fd >= 0) {
            report_admission((int)admission_fd, "REJECTED\n");
        }
        (void)fprintf(stderr, "video-cgroup-exec: atomic cgroup launch failed: %s\n",
                       strerror(errno));
        return 125;
    }

    if (child == 0) {
        (void)close((int)cgroup_fd);
        if (admission_fd >= 0) {
            (void)close((int)admission_fd);
        }
        execv(argv[command_index], &argv[command_index]);
        _exit(errno == ENOENT ? 127 : 126);
    }

    if (admission_fd >= 0) {
        report_admission((int)admission_fd, "ADMITTED\n");
    }

    while (waitpid(child, &status, 0) < 0) {
        if (errno == EINTR) {
            continue;
        }
        (void)fprintf(stderr, "video-cgroup-exec: waitpid failed: %s\n",
                       strerror(errno));
        return 125;
    }
    if (WIFEXITED(status)) {
        return WEXITSTATUS(status);
    }
    if (WIFSIGNALED(status)) {
        return 128 + WTERMSIG(status);
    }
    return 125;
}
