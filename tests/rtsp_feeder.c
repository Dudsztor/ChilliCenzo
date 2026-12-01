#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define MAX_CONNS 16
#define RX_BUF_CAP 262144
#define MAX_SDP_LEN 16384

enum ConnState {
    CONN_FREE = 0,
    CONN_RTSP = 1,
    CONN_RECORDING = 2,
    CONN_PLAYING = 3
};

typedef struct {
    SOCKET sock;
    int state;
    uint8_t *rx_buf;
    size_t rx_len;
    bool pending_describe;
    int pending_cseq;
    uint32_t session_id;
    uint64_t packets_sent;
    uint64_t bytes_sent;
} RtspConn;

static volatile LONG g_running = 1;
static RtspConn g_conns[MAX_CONNS];
static char g_sdp[MAX_SDP_LEN];
static size_t g_sdp_len = 0;
static bool g_has_sdp = false;
static uint32_t g_next_session = 10000001U;
static uint64_t g_total_rtp_packets = 0;
static uint64_t g_total_rtp_bytes = 0;
static int g_port = 8554;
static const char *g_stream_path = "live";

static BOOL WINAPI on_ctrl(DWORD ctrl_type) {
    (void)ctrl_type;
    InterlockedExchange(&g_running, 0);
    return TRUE;
}

static bool send_all(SOCKET s, const void *data, size_t len) {
    const uint8_t *p = (const uint8_t *)data;
    size_t sent = 0;
    while (sent < len) {
        int n = send(s, (const char *)(p + sent), (int)(len - sent), 0);
        if (n <= 0) return false;
        sent += (size_t)n;
    }
    return true;
}

static void close_conn(RtspConn *c) {
    if (c->sock != INVALID_SOCKET) {
        closesocket(c->sock);
        c->sock = INVALID_SOCKET;
    }
    if (c->rx_buf) {
        free(c->rx_buf);
        c->rx_buf = NULL;
    }
    c->state = CONN_FREE;
    c->rx_len = 0;
    c->pending_describe = false;
}

static int parse_cseq(const char *hdr) {
    const char *p = strstr(hdr, "CSeq:");
    if (!p) p = strstr(hdr, "cseq:");
    if (!p) return 1;
    p += 5;
    while (*p == ' ' || *p == '\t') p++;
    return atoi(p);
}

static int parse_content_length(const char *hdr) {
    const char *p = strstr(hdr, "Content-Length:");
    if (!p) p = strstr(hdr, "content-length:");
    if (!p) return 0;
    p += 15;
    while (*p == ' ' || *p == '\t') p++;
    return atoi(p);
}

static void parse_interleaved(const char *hdr, char *out_buf, size_t out_cap) {
    const char *p = strstr(hdr, "interleaved=");
    if (!p) {
        snprintf(out_buf, out_cap, "0-1");
        return;
    }
    p += 12;
    size_t i = 0;
    while (i + 1 < out_cap && *p && *p != ';' && *p != '\r' && *p != '\n' && *p != ' ') {
        out_buf[i++] = *p++;
    }
    out_buf[i] = '\0';
    if (i == 0) snprintf(out_buf, out_cap, "0-1");
}

static void send_describe_ok(RtspConn *c, int cseq) {
    char resp[MAX_SDP_LEN + 512];
    int hlen = snprintf(
        resp, sizeof(resp),
        "RTSP/1.0 200 OK\r\n"
        "CSeq: %d\r\n"
        "Content-Base: rtsp://127.0.0.1:%d/%s/\r\n"
        "Content-Type: application/sdp\r\n"
        "Content-Length: %zu\r\n\r\n",
        cseq, g_port, g_stream_path, g_sdp_len
    );
    if (hlen > 0 && (size_t)hlen + g_sdp_len < sizeof(resp)) {
        memcpy(resp + hlen, g_sdp, g_sdp_len);
        send_all(c->sock, resp, (size_t)hlen + g_sdp_len);
    }
}

static void flush_pending_describes(void) {
    if (!g_has_sdp) return;
    for (int i = 0; i < MAX_CONNS; ++i) {
        if (g_conns[i].state == CONN_RTSP && g_conns[i].pending_describe) {
            g_conns[i].pending_describe = false;
            send_describe_ok(&g_conns[i], g_conns[i].pending_cseq);
        }
    }
}

static void broadcast_interleaved(const uint8_t *pkt, size_t len) {
    g_total_rtp_packets++;
    g_total_rtp_bytes += len;
    for (int i = 0; i < MAX_CONNS; ++i) {
        if (g_conns[i].state == CONN_PLAYING) {
            if (!send_all(g_conns[i].sock, pkt, len)) {
                close_conn(&g_conns[i]);
            } else {
                g_conns[i].packets_sent++;
                g_conns[i].bytes_sent += len;
            }
        }
    }
}

static bool handle_rtsp_request(RtspConn *c, const char *hdr, const char *body, size_t body_len) {
    int cseq = parse_cseq(hdr);
    char resp[1024];

    if (strncmp(hdr, "OPTIONS ", 8) == 0) {
        int n = snprintf(
            resp, sizeof(resp),
            "RTSP/1.0 200 OK\r\n"
            "CSeq: %d\r\n"
            "Public: OPTIONS, ANNOUNCE, DESCRIBE, SETUP, RECORD, PLAY, PAUSE, TEARDOWN\r\n\r\n",
            cseq
        );
        return send_all(c->sock, resp, (size_t)n);
    }
    if (strncmp(hdr, "ANNOUNCE ", 9) == 0) {
        if (body_len > 0 && body_len < MAX_SDP_LEN) {
            memcpy(g_sdp, body, body_len);
            g_sdp[body_len] = '\0';
            g_sdp_len = body_len;
            g_has_sdp = true;
            flush_pending_describes();
        }
        int n = snprintf(resp, sizeof(resp), "RTSP/1.0 200 OK\r\nCSeq: %d\r\n\r\n", cseq);
        return send_all(c->sock, resp, (size_t)n);
    }
    if (strncmp(hdr, "DESCRIBE ", 9) == 0) {
        if (g_has_sdp) {
            send_describe_ok(c, cseq);
        } else {
            c->pending_describe = true;
            c->pending_cseq = cseq;
        }
        return true;
    }
    if (strncmp(hdr, "SETUP ", 6) == 0) {
        if (c->session_id == 0) c->session_id = g_next_session++;
        char ilv[32];
        parse_interleaved(hdr, ilv, sizeof(ilv));
        int n = snprintf(
            resp, sizeof(resp),
            "RTSP/1.0 200 OK\r\n"
            "CSeq: %d\r\n"
            "Session: %u;timeout=60\r\n"
            "Transport: RTP/AVP/TCP;unicast;interleaved=%s\r\n\r\n",
            cseq, c->session_id, ilv
        );
        return send_all(c->sock, resp, (size_t)n);
    }
    if (strncmp(hdr, "RECORD ", 7) == 0) {
        int n = snprintf(
            resp, sizeof(resp),
            "RTSP/1.0 200 OK\r\nCSeq: %d\r\nSession: %u\r\n\r\n",
            cseq, c->session_id
        );
        c->state = CONN_RECORDING;
        return send_all(c->sock, resp, (size_t)n);
    }
    if (strncmp(hdr, "PLAY ", 5) == 0) {
        int n = snprintf(
            resp, sizeof(resp),
            "RTSP/1.0 200 OK\r\nCSeq: %d\r\nSession: %u\r\nRange: npt=0.000-\r\n\r\n",
            cseq, c->session_id
        );
        c->state = CONN_PLAYING;
        return send_all(c->sock, resp, (size_t)n);
    }
    if (strncmp(hdr, "TEARDOWN ", 9) == 0) {
        int n = snprintf(
            resp, sizeof(resp),
            "RTSP/1.0 200 OK\r\nCSeq: %d\r\nSession: %u\r\n\r\n",
            cseq, c->session_id
        );
        send_all(c->sock, resp, (size_t)n);
        return false;
    }

    int n = snprintf(resp, sizeof(resp), "RTSP/1.0 200 OK\r\nCSeq: %d\r\n\r\n", cseq);
    return send_all(c->sock, resp, (size_t)n);
}

static void process_conn_rx(RtspConn *c) {
    while (c->rx_len > 0 && c->state != CONN_FREE) {
        if (c->rx_buf[0] == '$') {
            if (c->rx_len < 4) break;
            uint16_t pkt_len = (uint16_t)(((uint16_t)c->rx_buf[2] << 8) | (uint16_t)c->rx_buf[3]);
            size_t total = 4U + (size_t)pkt_len;
            if (c->rx_len < total) break;
            if (c->state == CONN_RECORDING) {
                broadcast_interleaved(c->rx_buf, total);
            }
            if (c->rx_len > total) {
                memmove(c->rx_buf, c->rx_buf + total, c->rx_len - total);
            }
            c->rx_len -= total;
            continue;
        }

        c->rx_buf[c->rx_len] = '\0';
        char *end = strstr((char *)c->rx_buf, "\r\n\r\n");
        if (!end) break;

        size_t hdr_len = (size_t)(end - (char *)c->rx_buf) + 4U;
        *end = '\0';
        int content_len = parse_content_length((char *)c->rx_buf);
        if (content_len < 0) content_len = 0;

        size_t total = hdr_len + (size_t)content_len;
        if (c->rx_len < total) {
            *end = '\r';
            break;
        }

        const char *body = (content_len > 0) ? (const char *)(c->rx_buf + hdr_len) : "";
        bool keep = handle_rtsp_request(c, (const char *)c->rx_buf, body, (size_t)content_len);
        if (!keep) {
            close_conn(c);
            break;
        }

        if (c->rx_len > total) {
            memmove(c->rx_buf, c->rx_buf + total, c->rx_len - total);
        }
        c->rx_len -= total;
    }
}

static HANDLE spawn_ffmpeg_pusher(
    const char *ffmpeg_bin,
    const char *input_path,
    int port,
    const char *path,
    int loop,
    int fps,
    int width,
    int height,
    bool transcode,
    HANDLE job
) {
    char cmd[1024];
    char scale_opt[128] = "";
    char codec_opt[256];

    if (width > 0 && height > 0) {
        snprintf(scale_opt, sizeof(scale_opt), "-vf scale=%d:%d ", width, height);
        transcode = true;
    }
    if (fps > 0 && transcode) {
        char fps_buf[32];
        snprintf(fps_buf, sizeof(fps_buf), "-r %d ", fps);
        strncat(scale_opt, fps_buf, sizeof(scale_opt) - strlen(scale_opt) - 1);
    }

    if (transcode) {
        snprintf(
            codec_opt, sizeof(codec_opt),
            "%s-c:v libx264 -preset ultrafast -tune zerolatency -pix_fmt yuv420p -c:a aac -ar 16000 -ac 1",
            scale_opt
        );
    } else {
        snprintf(codec_opt, sizeof(codec_opt), "-c copy");
    }

    snprintf(
        cmd, sizeof(cmd),
        "\"%s\" -hide_banner -loglevel warning -re %s-i \"%s\" %s -f rtsp -rtsp_transport tcp rtsp://127.0.0.1:%d/%s",
        ffmpeg_bin,
        loop ? "-stream_loop -1 " : "",
        input_path,
        codec_opt,
        port,
        path
    );

    STARTUPINFOA si = {0};
    si.cb = sizeof(si);
    PROCESS_INFORMATION pi = {0};
    if (!CreateProcessA(NULL, cmd, NULL, NULL, FALSE, CREATE_NO_WINDOW, NULL, NULL, &si, &pi)) {
        return NULL;
    }
    if (job) {
        AssignProcessToJobObject(job, pi.hProcess);
    }
    CloseHandle(pi.hThread);
    return pi.hProcess;
}

int main(int argc, char **argv) {
    const char *input_path = NULL;
    const char *ffmpeg_bin = "ffmpeg";
    const char *stream_path = "live";
    int port = 8554;
    int loop = 1;
    int fps = 0;
    int width = 0;
    int height = 0;
    bool transcode = false;

    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--input") == 0 && i + 1 < argc) input_path = argv[++i];
        else if (strcmp(argv[i], "--port") == 0 && i + 1 < argc) port = atoi(argv[++i]);
        else if (strcmp(argv[i], "--path") == 0 && i + 1 < argc) stream_path = argv[++i];
        else if (strcmp(argv[i], "--loop") == 0 && i + 1 < argc) loop = atoi(argv[++i]);
        else if (strcmp(argv[i], "--fps") == 0 && i + 1 < argc) fps = atoi(argv[++i]);
        else if (strcmp(argv[i], "--width") == 0 && i + 1 < argc) width = atoi(argv[++i]);
        else if (strcmp(argv[i], "--height") == 0 && i + 1 < argc) height = atoi(argv[++i]);
        else if (strcmp(argv[i], "--ffmpeg") == 0 && i + 1 < argc) ffmpeg_bin = argv[++i];
        else if (strcmp(argv[i], "--transcode") == 0) transcode = true;
    }

    g_port = port;
    g_stream_path = stream_path;

    SetConsoleCtrlHandler(on_ctrl, TRUE);

    WSADATA wsa;
    if (WSAStartup(MAKEWORD(2, 2), &wsa) != 0) return 1;

    for (int i = 0; i < MAX_CONNS; ++i) {
        g_conns[i].sock = INVALID_SOCKET;
        g_conns[i].state = CONN_FREE;
    }

    SOCKET listen_sock = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (listen_sock == INVALID_SOCKET) {
        WSACleanup();
        return 1;
    }

    BOOL reuse = TRUE;
    setsockopt(listen_sock, SOL_SOCKET, SO_REUSEADDR, (const char *)&reuse, sizeof(reuse));

    struct sockaddr_in addr = {0};
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    addr.sin_port = htons((uint16_t)port);

    if (bind(listen_sock, (struct sockaddr *)&addr, sizeof(addr)) == SOCKET_ERROR ||
        listen(listen_sock, 8) == SOCKET_ERROR) {
        closesocket(listen_sock);
        WSACleanup();
        return 1;
    }

    HANDLE job = CreateJobObjectA(NULL, NULL);
    if (job) {
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION jeli = {0};
        jeli.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        SetInformationJobObject(job, JobObjectExtendedLimitInformation, &jeli, sizeof(jeli));
    }

    HANDLE pusher_proc = NULL;
    if (input_path && input_path[0] != '\0') {
        pusher_proc = spawn_ffmpeg_pusher(
            ffmpeg_bin, input_path, port, stream_path, loop, fps, width, height, transcode, job
        );
        if (!pusher_proc) {
            fprintf(stderr, "[RTSP_FEEDER] Failed to launch ffmpeg for %s\n", input_path);
            closesocket(listen_sock);
            if (job) CloseHandle(job);
            WSACleanup();
            return 1;
        }
    }

    printf("[RTSP_FEEDER] Serving rtsp://127.0.0.1:%d/%s (input=%s, loop=%d)\n",
           port, stream_path, input_path ? input_path : "external", loop);
    fflush(stdout);

    uint64_t last_log_ms = GetTickCount64();

    while (InterlockedCompareExchange(&g_running, 1, 1) == 1) {
        if (pusher_proc && WaitForSingleObject(pusher_proc, 0) == WAIT_OBJECT_0) {
            if (!loop) break;
            CloseHandle(pusher_proc);
            pusher_proc = spawn_ffmpeg_pusher(
                ffmpeg_bin, input_path, port, stream_path, loop, fps, width, height, transcode, job
            );
        }

        fd_set readfds;
        FD_ZERO(&readfds);
        FD_SET(listen_sock, &readfds);

        for (int i = 0; i < MAX_CONNS; ++i) {
            if (g_conns[i].state != CONN_FREE) {
                FD_SET(g_conns[i].sock, &readfds);
            }
        }

        struct timeval tv;
        tv.tv_sec = 0;
        tv.tv_usec = 20000;
        int ready = select(0, &readfds, NULL, NULL, &tv);

        if (ready > 0) {
            if (FD_ISSET(listen_sock, &readfds)) {
                SOCKET cs = accept(listen_sock, NULL, NULL);
                if (cs != INVALID_SOCKET) {
                    int slot = -1;
                    for (int i = 0; i < MAX_CONNS; ++i) {
                        if (g_conns[i].state == CONN_FREE) {
                            slot = i;
                            break;
                        }
                    }
                    if (slot >= 0) {
                        BOOL nodelay = TRUE;
                        setsockopt(cs, IPPROTO_TCP, TCP_NODELAY, (const char *)&nodelay, sizeof(nodelay));
                        g_conns[slot].sock = cs;
                        g_conns[slot].state = CONN_RTSP;
                        g_conns[slot].rx_buf = (uint8_t *)malloc(RX_BUF_CAP + 1);
                        g_conns[slot].rx_len = 0;
                        g_conns[slot].pending_describe = false;
                        g_conns[slot].pending_cseq = 0;
                        g_conns[slot].session_id = 0;
                        g_conns[slot].packets_sent = 0;
                        g_conns[slot].bytes_sent = 0;
                        if (!g_conns[slot].rx_buf) {
                            close_conn(&g_conns[slot]);
                        }
                    } else {
                        closesocket(cs);
                    }
                }
            }

            for (int i = 0; i < MAX_CONNS; ++i) {
                if (g_conns[i].state != CONN_FREE && FD_ISSET(g_conns[i].sock, &readfds)) {
                    size_t avail = RX_BUF_CAP - g_conns[i].rx_len;
                    if (avail == 0) {
                        close_conn(&g_conns[i]);
                        continue;
                    }
                    int n = recv(g_conns[i].sock, (char *)(g_conns[i].rx_buf + g_conns[i].rx_len), (int)avail, 0);
                    if (n <= 0) {
                        close_conn(&g_conns[i]);
                    } else {
                        g_conns[i].rx_len += (size_t)n;
                        process_conn_rx(&g_conns[i]);
                    }
                }
            }
        }

        uint64_t now_ms = GetTickCount64();
        if (now_ms - last_log_ms >= 2000) {
            last_log_ms = now_ms;
            int clients = 0;
            for (int i = 0; i < MAX_CONNS; ++i) {
                if (g_conns[i].state == CONN_PLAYING) clients++;
            }
            printf("[RTSP_FEEDER] sdp=%d clients=%d rtp_pkts=%llu rtp_mb=%.2f\n",
                   g_has_sdp ? 1 : 0, clients,
                   (unsigned long long)g_total_rtp_packets,
                   (double)g_total_rtp_bytes / (1024.0 * 1024.0));
            fflush(stdout);
        }
    }

    for (int i = 0; i < MAX_CONNS; ++i) {
        close_conn(&g_conns[i]);
    }
    closesocket(listen_sock);
    if (pusher_proc) {
        TerminateProcess(pusher_proc, 0);
        CloseHandle(pusher_proc);
    }
    if (job) CloseHandle(job);
    WSACleanup();
    return 0;
}
