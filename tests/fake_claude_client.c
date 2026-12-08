/* A process that stands in for tests/fake_claude.py at the cost of a C program.

   tests/run.py compiles it once per run. It sends its arguments, working
   directory, environment and stdin to the fake_claude server the test worker
   runs ($FAKE_CLAUDE_SOCKET), then prints the reply's stdout and stderr and
   exits with its status. Killing it closes the connection, which stops the call;
   when the server closes the connection without a full reply, it exits 98.
   With no $FAKE_CLAUDE_SOCKET it runs the Python fake itself (FAKE_CLAUDE_SCRIPT,
   set at compile time). */
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

extern char **environ;

static char *buf;
static size_t len, cap;

static void put(const void *data, size_t n) {
    if (len + n > cap) {
        cap = (len + n) * 2;
        buf = realloc(buf, cap);
        if (!buf) { perror("fake_claude_client"); exit(98); }
    }
    memcpy(buf + len, data, n);
    len += n;
}

static void put_field(const char *data, size_t n) {
    uint32_t size = (uint32_t)n;
    put(&size, 4);
    put(data, n);
}

static void put_count(size_t n) {
    uint32_t size = (uint32_t)n;
    put(&size, 4);
}

static int read_all(int fd, void *data, size_t n) {
    char *p = data;
    while (n) {
        ssize_t got = read(fd, p, n);
        if (got < 0 && errno == EINTR) continue;
        if (got <= 0) return -1;
        p += got;
        n -= (size_t)got;
    }
    return 0;
}

static void write_all(int fd, const char *p, size_t n) {
    while (n) {
        ssize_t done = write(fd, p, n);
        if (done < 0 && errno == EINTR) continue;
        if (done <= 0) return;
        p += done;
        n -= (size_t)done;
    }
}

int main(int argc, char **argv) {
    const char *path = getenv("FAKE_CLAUDE_SOCKET");
    if (!path || !*path) {
        char *args[argc + 3];
        args[0] = "python3";
        args[1] = FAKE_CLAUDE_SCRIPT;
        for (int i = 1; i <= argc; i++) args[i + 1] = argv[i];
        execvp("python3", args);
        perror("fake_claude_client: python3");
        return 99;
    }
    put_count((size_t)argc - 1);
    for (int i = 1; i < argc; i++) put_field(argv[i], strlen(argv[i]));
    char cwd[4096];
    if (!getcwd(cwd, sizeof cwd)) { perror("fake_claude_client: getcwd"); return 98; }
    put_field(cwd, strlen(cwd));
    size_t envc = 0;
    while (environ[envc]) envc++;
    put_count(envc);
    for (size_t i = 0; i < envc; i++) put_field(environ[i], strlen(environ[i]));
    size_t at = len;
    put_count(0);
    char chunk[65536];
    ssize_t got;
    size_t input = 0;
    while ((got = read(0, chunk, sizeof chunk)) != 0) {
        if (got < 0) { if (errno == EINTR) continue; break; }
        put(chunk, (size_t)got);
        input += (size_t)got;
    }
    uint32_t input32 = (uint32_t)input;
    memcpy(buf + at, &input32, 4);

    struct sockaddr_un addr = {.sun_family = AF_UNIX};
    if (strlen(path) >= sizeof addr.sun_path) {
        fprintf(stderr, "fake_claude_client: socket path too long: %s\n", path);
        return 98;
    }
    memcpy(addr.sun_path, path, strlen(path) + 1);
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0 || connect(fd, (struct sockaddr *)&addr, sizeof addr) != 0) {
        perror("fake_claude_client: connect");
        return 98;
    }
    uint32_t total = (uint32_t)len;
    write_all(fd, (char *)&total, 4);
    write_all(fd, buf, len);
    int32_t code;
    uint32_t sizes[2];
    if (read_all(fd, &code, 4) || read_all(fd, sizes, 8)) {
        fprintf(stderr, "fake_claude_client: no reply\n");
        return 98;
    }
    for (int stream = 0; stream < 2; stream++) {
        char *data = malloc(sizes[stream] + 1);
        if (!data || read_all(fd, data, sizes[stream])) {
            fprintf(stderr, "fake_claude_client: short reply\n");
            return 98;
        }
        write_all(stream ? 2 : 1, data, sizes[stream]);
        free(data);
    }
    return code;
}
