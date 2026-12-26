/* Disposable loopback fixture. Use a real native listener and ordinary llama-server argv. */
#include <arpa/inet.h>
#include <signal.h>
#include <pthread.h>
#include <stdint.h>
#include <sys/time.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/socket.h>
#include <unistd.h>

static int authenticated, ollama;

static void *reply(void *socket_id) {
    int fd = (int)(intptr_t)socket_id;
    FILE *in = fdopen(fd, "r");
    char line[4096], method[16], path[256];
    int allowed = !authenticated;
    size_t length = 0;
    if (!in) { close(fd); return NULL; }
    if (!fgets(line, sizeof line, in) || sscanf(line, "%15s %255s", method, path) != 2) goto done;
    while (fgets(line, sizeof line, in) && strcmp(line, "\r\n")) {
        if (!strncasecmp(line, "Content-Length: ", 16)) length = strtoul(line + 16, NULL, 10);
        if (!strcmp(line, "Authorization: Bearer synthetic:test-token+01=\r\n")) allowed = 1;
    }
    if (length >= sizeof line || fread(line, 1, length, in) != length) goto done;
    line[length] = 0;
    const char *status = "200 OK", *body = "{}";
    if (!allowed) status = "401 Unauthorized";
    else if (ollama && !strcmp(path, "/api/version"))
        body = "{\"version\":\"0.40.26\"}";
    else if (ollama && !strcmp(path, "/api/status"))
        body = "{\"cloud\":{\"disabled\":true}}";
    else if (ollama && !strcmp(path, "/api/tags"))
        body = "{\"models\":[{\"name\":\"same:7b\",\"model\":\"same:7b\",\"details\":{\"format\":\"gguf\"}}]}";
    else if (!strcmp(method, "GET") && !strcmp(path, "/v1/models"))
        body = "{\"data\":[{\"id\":\"same:7b\"}]}";
    else if (!strcmp(method, "GET") && !strcmp(path, "/models"))
        body = "{\"data\":[{\"id\":\"same:7b\",\"path\":\"/models/cold.gguf\",\"status\":{\"value\":\"unloaded\"}}]}";
    else if (!strcmp(method, "POST") && !strcmp(path, "/v1/embeddings") && strstr(line, "same:7b")) {
        body = "{\"data\":[{\"embedding\":[0.5]}]}";
        puts("delivered");
        fflush(stdout);
    } else status = "404 Not Found";
    dprintf(fd, "HTTP/1.1 %s\r\nContent-Type: application/json\r\nContent-Length: %zu\r\nConnection: close\r\n\r\n%s",
            status, strlen(body), body);
done:
    fclose(in);
    return NULL;
}

int main(int argc, char **argv) {
    ollama = argc == 2 && !strcmp(argv[1], "serve");
    int port = ollama ? 11434 : 0;
    for (int i = 1; i + 1 < argc; i++) {
        if (!strcmp(argv[i], "--port")) port = atoi(argv[i + 1]);
        if (!strcmp(argv[i], "--api-key")) authenticated = 1;
    }
    if (port < 1024 || port > 65535) return 1;
    signal(SIGPIPE, SIG_IGN);
    struct sockaddr_in addr = {.sin_family=AF_INET, .sin_port=htons(port), .sin_addr.s_addr=htonl(INADDR_LOOPBACK)};
    int server = socket(AF_INET, SOCK_STREAM, 0), reuse = 1;
    if (server < 0 || setsockopt(server, SOL_SOCKET, SO_REUSEADDR, &reuse, sizeof reuse) ||
        bind(server, (void *)&addr, sizeof addr) || listen(server, 16)) return 1;
    puts("ready");
    fflush(stdout);
    for (;;) {
        int client = accept(server, NULL, NULL);
        if (client < 0) return 1;
        struct timeval timeout = {.tv_sec=10};
        pthread_t worker;
        if (setsockopt(client, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof timeout) ||
            pthread_create(&worker, NULL, reply, (void *)(intptr_t)client)) return 1;
        pthread_detach(worker);
    }
}
