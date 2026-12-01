#include "protocol.h"

#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    HANDLE pipe;
    CRITICAL_SECTION lock;
    uint8_t latest[SLOT_AUDIO_SIZE];
    uint32_t latest_len;
    volatile LONG active;
    volatile LONG stop;
} AudioPipeCtx;

static HANDLE connect_pipe(void) {
    for (int attempt = 0; attempt < 100; ++attempt) {
        HANDLE h = CreateFileA(PIPE_NAME, GENERIC_READ | GENERIC_WRITE, 0, NULL, OPEN_EXISTING, 0, NULL);
        if (h != INVALID_HANDLE_VALUE) {
            DWORD mode = PIPE_READMODE_MESSAGE;
            SetNamedPipeHandleState(h, &mode, NULL, NULL);
            return h;
        }
        WaitNamedPipeA(PIPE_NAME, 100);
    }
    return INVALID_HANDLE_VALUE;
}

static bool send_msg(HANDLE pipe, const ControlMsg *msg) {
    DWORD written = 0;
    BOOL ok = WriteFile(pipe, msg, sizeof(ControlMsg), &written, NULL);
    return ok && written == sizeof(ControlMsg);
}

static uint64_t now_ns(LARGE_INTEGER freq) {
    LARGE_INTEGER counter;
    QueryPerformanceCounter(&counter);
    return (uint64_t)((counter.QuadPart * 1000000000ULL) / (uint64_t)freq.QuadPart);
}

static void qpc_wait_until(LARGE_INTEGER freq, LARGE_INTEGER start_cnt, double target_sec) {
    while (1) {
        LARGE_INTEGER cur_cnt;
        QueryPerformanceCounter(&cur_cnt);
        double elapsed = (double)(cur_cnt.QuadPart - start_cnt.QuadPart) / (double)freq.QuadPart;
        if (elapsed >= target_sec) break;
        if (target_sec - elapsed > 0.005) {
            SwitchToThread();
        }
    }
}

static DWORD WINAPI audio_reader_thread(LPVOID param) {
    AudioPipeCtx *ctx = (AudioPipeCtx *)param;
    if (!ConnectNamedPipe(ctx->pipe, NULL) && GetLastError() != ERROR_PIPE_CONNECTED) {
        return 0;
    }
    InterlockedExchange(&ctx->active, 1);
    uint8_t buf[1024];
    while (InterlockedCompareExchange(&ctx->stop, 0, 0) == 0) {
        size_t got = 0;
        while (got < sizeof(buf)) {
            DWORD rd = 0;
            BOOL ok = ReadFile(ctx->pipe, buf + got, (DWORD)(sizeof(buf) - got), &rd, NULL);
            if (!ok || rd == 0) goto done;
            got += (size_t)rd;
        }
        EnterCriticalSection(&ctx->lock);
        memcpy(ctx->latest, buf, sizeof(buf));
        ctx->latest_len = (uint32_t)sizeof(buf);
        LeaveCriticalSection(&ctx->lock);
    }
done:
    InterlockedExchange(&ctx->active, 0);
    return 0;
}

static bool read_exact_pipe(HANDLE h, uint8_t *dst, size_t len) {
    size_t got = 0;
    while (got < len) {
        DWORD rd = 0;
        BOOL ok = ReadFile(h, dst + got, (DWORD)(len - got), &rd, NULL);
        if (!ok || rd == 0) return false;
        got += (size_t)rd;
    }
    return true;
}

int main(int argc, char **argv) {
    int fps = 60;
    int duration_sec = 15;
    int width = 1280;
    int height = 720;
    const char *rtsp_url = "rtsp://127.0.0.1:8554/live";
    const char *ffmpeg_bin = "ffmpeg";
    bool sim_mode = false;
    uint32_t mask_flags = MASK_ALL;

    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--fps") == 0 && i + 1 < argc) fps = atoi(argv[++i]);
        else if (strcmp(argv[i], "--duration") == 0 && i + 1 < argc) duration_sec = atoi(argv[++i]);
        else if (strcmp(argv[i], "--width") == 0 && i + 1 < argc) width = atoi(argv[++i]);
        else if (strcmp(argv[i], "--height") == 0 && i + 1 < argc) height = atoi(argv[++i]);
        else if (strcmp(argv[i], "--rtsp") == 0 && i + 1 < argc) rtsp_url = argv[++i];
        else if (strcmp(argv[i], "--ffmpeg") == 0 && i + 1 < argc) ffmpeg_bin = argv[++i];
        else if (strcmp(argv[i], "--mask") == 0 && i + 1 < argc) mask_flags = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--sim") == 0) sim_mode = true;
    }

    if (width < 64) width = 64;
    if (height < 64) height = 64;
    if (width & 1) width--;
    if (height & 1) height--;

    size_t frame_bytes = (size_t)width * (size_t)height * 3U / 2U;
    if (frame_bytes > SLOT_VIDEO_SIZE) {
        fprintf(stderr, "[PRODUCER] Frame %dx%d YUV420p (%zu bytes) exceeds SLOT_VIDEO_SIZE (%d)\n",
                width, height, frame_bytes, SLOT_VIDEO_SIZE);
        return 1;
    }

    HANDLE shm_map = OpenFileMappingA(FILE_MAP_ALL_ACCESS, FALSE, SHM_NAME);
    if (!shm_map) return 1;

    ShmArena *arena = (ShmArena *)MapViewOfFile(shm_map, FILE_MAP_ALL_ACCESS, 0, 0, sizeof(ShmArena));
    if (!arena) {
        CloseHandle(shm_map);
        return 1;
    }

    HANDLE pipe = connect_pipe();
    if (pipe == INVALID_HANDLE_VALUE) {
        UnmapViewOfFile(arena);
        CloseHandle(shm_map);
        return 1;
    }

    ControlMsg reg = {0};
    reg.type = MSG_REGISTER;
    reg.role = ROLE_PRODUCER;
    send_msg(pipe, &reg);

    LARGE_INTEGER freq, start_cnt;
    QueryPerformanceFrequency(&freq);
    QueryPerformanceCounter(&start_cnt);

    uint64_t total_frames = (duration_sec > 0) ? ((uint64_t)fps * (uint64_t)duration_sec) : 0;
    uint32_t cursor = 0;

    if (sim_mode) {
        for (uint64_t frame_id = 0; total_frames == 0 || frame_id < total_frames; ++frame_id) {
            double target_sec = (double)frame_id / (double)fps;
            qpc_wait_until(freq, start_cnt, target_sec);

            LARGE_INTEGER t0, t1;
            QueryPerformanceCounter(&t0);

            int chosen_slot = -1;
            for (uint32_t probe = 0; probe < NUM_SLOTS; ++probe) {
                uint32_t idx = (cursor + probe) % NUM_SLOTS;
                if (InterlockedCompareExchange(&arena->slots[idx].state, SLOT_WRITING, SLOT_FREE) == SLOT_FREE) {
                    chosen_slot = (int)idx;
                    cursor = (idx + 1) % NUM_SLOTS;
                    break;
                }
            }

            if (chosen_slot < 0) {
                InterlockedIncrement64(&arena->total_dropped);
                continue;
            }

            FrameSlot *slot = &arena->slots[chosen_slot];
            uint64_t ts = now_ns(freq);
            slot->frame_id = frame_id;
            slot->timestamp_ns = ts;
            slot->width = (uint32_t)width;
            slot->height = (uint32_t)height;
            slot->pix_fmt = PIX_FMT_SIM;
            slot->video_len = (uint32_t)frame_bytes;
            slot->audio_len = 1024;
            slot->video_data[0] = (uint8_t)((frame_id * 7 + 1) & 0xFF);
            slot->video_data[1] = (uint8_t)((frame_id % 5) + 1);
            slot->video_data[16] = (uint8_t)((frame_id * 13 + 3) & 0xFF);
            slot->audio_data[0] = (uint8_t)((frame_id % 3 == 0) ? 0x9A : 0x10);

            InterlockedExchange(&slot->state, SLOT_READY);
            InterlockedIncrement64(&arena->total_published);

            QueryPerformanceCounter(&t1);
            uint32_t proc_us = (uint32_t)(((t1.QuadPart - t0.QuadPart) * 1000000ULL) / (uint64_t)freq.QuadPart);

            ControlMsg pub = {0};
            pub.type = MSG_FRAME_PUBLISHED;
            pub.role = ROLE_PRODUCER;
            pub.slot_idx = (uint32_t)chosen_slot;
            pub.frame_id = frame_id;
            pub.timestamp_ns = ts;
            pub.proc_us = proc_us;
            pub.mask_flags = mask_flags;
            if (!send_msg(pipe, &pub)) break;
        }
    } else {
        char audio_pipe_name[128];
        snprintf(audio_pipe_name, sizeof(audio_pipe_name), "\\\\.\\pipe\\rtsp_audio_in_%lu",
                 (unsigned long)GetCurrentProcessId());

        AudioPipeCtx actx = {0};
        InitializeCriticalSection(&actx.lock);
        actx.pipe = CreateNamedPipeA(
            audio_pipe_name,
            PIPE_ACCESS_INBOUND,
            PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT,
            1, 65536, 65536, 0, NULL
        );

        HANDLE audio_thread = NULL;
        if (actx.pipe != INVALID_HANDLE_VALUE) {
            audio_thread = CreateThread(NULL, 0, audio_reader_thread, &actx, 0, NULL);
        }

        SECURITY_ATTRIBUTES sa = {0};
        sa.nLength = sizeof(sa);
        sa.bInheritHandle = TRUE;

        HANDLE rd_vid = NULL, wr_vid = NULL;
        if (!CreatePipe(&rd_vid, &wr_vid, &sa, (DWORD)(frame_bytes * 2U))) {
            CloseHandle(pipe);
            UnmapViewOfFile(arena);
            CloseHandle(shm_map);
            return 1;
        }
        SetHandleInformation(rd_vid, HANDLE_FLAG_INHERIT, 0);

        char cmd[1024];
        snprintf(
            cmd, sizeof(cmd),
            "\"%s\" -hide_banner -loglevel error -rtsp_transport tcp -i \"%s\" "
            "-map 0:v:0 -vf scale=%d:%d -r %d -pix_fmt yuv420p -f rawvideo pipe:1 "
            "-map 0:a:0? -vn -f s16le -ar 16000 -ac 1 -y \"%s\"",
            ffmpeg_bin, rtsp_url, width, height, fps, audio_pipe_name
        );

        STARTUPINFOA si = {0};
        si.cb = sizeof(si);
        si.dwFlags = STARTF_USESTDHANDLES;
        si.hStdOutput = wr_vid;
        si.hStdError = GetStdHandle(STD_ERROR_HANDLE);
        si.hStdInput = INVALID_HANDLE_VALUE;

        PROCESS_INFORMATION pi = {0};
        BOOL started = CreateProcessA(NULL, cmd, NULL, NULL, TRUE, CREATE_NO_WINDOW, NULL, NULL, &si, &pi);
        CloseHandle(wr_vid);

        if (!started) {
            fprintf(stderr, "[PRODUCER] Failed to start ffmpeg RTSP reader for %s\n", rtsp_url);
            CloseHandle(rd_vid);
            InterlockedExchange(&actx.stop, 1);
            if (actx.pipe != INVALID_HANDLE_VALUE) CloseHandle(actx.pipe);
            if (audio_thread) WaitForSingleObject(audio_thread, 500);
            DeleteCriticalSection(&actx.lock);
            CloseHandle(pipe);
            UnmapViewOfFile(arena);
            CloseHandle(shm_map);
            return 1;
        }

        uint8_t *drop_scratch = (uint8_t *)malloc(frame_bytes);
        uint64_t frame_id = 0;

        while (total_frames == 0 || frame_id < total_frames) {
            LARGE_INTEGER t0, t1;
            QueryPerformanceCounter(&t0);

            int chosen_slot = -1;
            for (uint32_t probe = 0; probe < NUM_SLOTS; ++probe) {
                uint32_t idx = (cursor + probe) % NUM_SLOTS;
                if (InterlockedCompareExchange(&arena->slots[idx].state, SLOT_WRITING, SLOT_FREE) == SLOT_FREE) {
                    chosen_slot = (int)idx;
                    cursor = (idx + 1) % NUM_SLOTS;
                    break;
                }
            }

            if (chosen_slot < 0) {
                if (!drop_scratch || !read_exact_pipe(rd_vid, drop_scratch, frame_bytes)) break;
                InterlockedIncrement64(&arena->total_dropped);
                frame_id++;
                continue;
            }

            FrameSlot *slot = &arena->slots[chosen_slot];
            if (!read_exact_pipe(rd_vid, slot->video_data, frame_bytes)) {
                InterlockedExchange(&slot->state, SLOT_FREE);
                break;
            }

            uint64_t ts = now_ns(freq);
            slot->frame_id = frame_id;
            slot->timestamp_ns = ts;
            slot->width = (uint32_t)width;
            slot->height = (uint32_t)height;
            slot->pix_fmt = PIX_FMT_YUV420P;
            slot->video_len = (uint32_t)frame_bytes;

            EnterCriticalSection(&actx.lock);
            if (actx.latest_len > 0) {
                memcpy(slot->audio_data, actx.latest, actx.latest_len);
                slot->audio_len = actx.latest_len;
            } else {
                slot->audio_len = 0;
            }
            LeaveCriticalSection(&actx.lock);

            InterlockedExchange(&slot->state, SLOT_READY);
            InterlockedIncrement64(&arena->total_published);

            QueryPerformanceCounter(&t1);
            uint32_t proc_us = (uint32_t)(((t1.QuadPart - t0.QuadPart) * 1000000ULL) / (uint64_t)freq.QuadPart);

            ControlMsg pub = {0};
            pub.type = MSG_FRAME_PUBLISHED;
            pub.role = ROLE_PRODUCER;
            pub.slot_idx = (uint32_t)chosen_slot;
            pub.frame_id = frame_id;
            pub.timestamp_ns = ts;
            pub.proc_us = proc_us;
            pub.mask_flags = mask_flags;
            if (!send_msg(pipe, &pub)) break;
            frame_id++;
        }

        if (drop_scratch) free(drop_scratch);
        TerminateProcess(pi.hProcess, 0);
        CloseHandle(pi.hThread);
        CloseHandle(pi.hProcess);
        CloseHandle(rd_vid);
        InterlockedExchange(&actx.stop, 1);
        if (actx.pipe != INVALID_HANDLE_VALUE) {
            CancelIoEx(actx.pipe, NULL);
            CloseHandle(actx.pipe);
        }
        if (audio_thread) {
            WaitForSingleObject(audio_thread, 500);
            CloseHandle(audio_thread);
        }
        DeleteCriticalSection(&actx.lock);
    }

    ControlMsg eof = {0};
    eof.type = MSG_PRODUCER_EOF;
    eof.role = ROLE_PRODUCER;
    send_msg(pipe, &eof);

    CloseHandle(pipe);
    UnmapViewOfFile(arena);
    CloseHandle(shm_map);
    return 0;
}
