#include "protocol.h"

#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define RING_CAP 64

typedef struct {
    bool valid;
    ControlMsg msg;
} RingEntry;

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

static bool recv_msg(HANDLE pipe, ControlMsg *msg) {
    DWORD read_bytes = 0;
    BOOL ok = ReadFile(pipe, msg, sizeof(ControlMsg), &read_bytes, NULL);
    return ok && read_bytes == sizeof(ControlMsg);
}

static void qpc_sleep_ms(LARGE_INTEGER freq, int ms) {
    if (ms <= 0) return;
    LARGE_INTEGER t0, t1;
    QueryPerformanceCounter(&t0);
    double target = (double)ms / 1000.0;
    while (1) {
        QueryPerformanceCounter(&t1);
        if (((double)(t1.QuadPart - t0.QuadPart) / (double)freq.QuadPart) >= target) break;
    }
}

static void pixelate_plane(uint8_t *plane, uint32_t stride, uint32_t pw, uint32_t ph,
                           uint32_t x0, uint32_t y0, uint32_t x1, uint32_t y1, uint32_t block) {
    if (x0 >= pw || y0 >= ph) return;
    if (x1 > pw) x1 = pw;
    if (y1 > ph) y1 = ph;
    for (uint32_t by = y0; by < y1; by += block) {
        uint32_t bh = (by + block <= y1) ? block : (y1 - by);
        for (uint32_t bx = x0; bx < x1; bx += block) {
            uint32_t bw = (bx + block <= x1) ? block : (x1 - bx);
            uint32_t sum = 0;
            uint32_t cnt = bh * bw;
            for (uint32_t yy = by; yy < by + bh; ++yy) {
                const uint8_t *row = &plane[yy * stride + bx];
                for (uint32_t xx = 0; xx < bw; ++xx) {
                    sum += row[xx];
                }
            }
            uint8_t avg = (uint8_t)(sum / cnt);
            for (uint32_t yy = by; yy < by + bh; ++yy) {
                memset(&plane[yy * stride + bx], avg, bw);
            }
        }
    }
}

static uint32_t apply_zero_copy_censor(ShmArena *arena, const ControlMsg *msg, LARGE_INTEGER freq, int sleep_ms) {
    if (msg->slot_idx >= NUM_SLOTS) return 0;
    LARGE_INTEGER t0, t1;
    QueryPerformanceCounter(&t0);

    FrameSlot *slot = &arena->slots[msg->slot_idx];
    if (msg->box_count > 0) {
        if (slot->pix_fmt == PIX_FMT_YUV420P && slot->width > 0 && slot->height > 0) {
            uint32_t w = slot->width;
            uint32_t h = slot->height;
            uint32_t y_size = w * h;
            uint32_t uv_w = w / 2U;
            uint32_t uv_h = h / 2U;
            uint32_t uv_size = uv_w * uv_h;
            if (y_size + 2U * uv_size <= SLOT_VIDEO_SIZE) {
                uint8_t *y_plane = slot->video_data;
                uint8_t *u_plane = slot->video_data + y_size;
                uint8_t *v_plane = u_plane + uv_size;
                for (uint32_t b = 0; b < msg->box_count && b < MAX_BOXES; ++b) {
                    uint32_t x0 = msg->boxes[b].x;
                    uint32_t y0 = msg->boxes[b].y;
                    uint32_t x1 = x0 + msg->boxes[b].w;
                    uint32_t y1 = y0 + msg->boxes[b].h;
                    uint32_t block = (msg->boxes[b].w >= 96) ? 16U : 12U;
                    pixelate_plane(y_plane, w, w, h, x0, y0, x1, y1, block);
                    pixelate_plane(u_plane, uv_w, uv_w, uv_h, x0 / 2U, y0 / 2U, (x1 + 1U) / 2U, (y1 + 1U) / 2U, block / 2U);
                    pixelate_plane(v_plane, uv_w, uv_w, uv_h, x0 / 2U, y0 / 2U, (x1 + 1U) / 2U, (y1 + 1U) / 2U, block / 2U);
                }
            }
        } else {
            for (uint32_t b = 0; b < msg->box_count && b < MAX_BOXES; ++b) {
                size_t offset = ((size_t)msg->boxes[b].y * 64 + (size_t)msg->boxes[b].x) % (SLOT_VIDEO_SIZE - 64);
                memset(&slot->video_data[offset], 0x00, 64);
            }
        }
    }
    if (sleep_ms > 0) qpc_sleep_ms(freq, sleep_ms);

    QueryPerformanceCounter(&t1);
    return (uint32_t)(((t1.QuadPart - t0.QuadPart) * 1000000ULL) / (uint64_t)freq.QuadPart);
}

int main(int argc, char **argv) {
    uint32_t role = ROLE_FACE_CENSOR;
    int sleep_ms = 0;
    int jitter_wait_ms = 150;
    uint64_t shard = 0;
    uint64_t total_shards = 1;

    for (int i = 1; i < argc - 1; i += 2) {
        if (strcmp(argv[i], "--role") == 0) role = (uint32_t)atoi(argv[i + 1]);
        else if (strcmp(argv[i], "--sleep-ms") == 0) sleep_ms = atoi(argv[i + 1]);
        else if (strcmp(argv[i], "--jitter-wait-ms") == 0) jitter_wait_ms = atoi(argv[i + 1]);
        else if (strcmp(argv[i], "--shard") == 0) shard = (uint64_t)atoll(argv[i + 1]);
        else if (strcmp(argv[i], "--total-shards") == 0) total_shards = (uint64_t)atoll(argv[i + 1]);
    }
    if (total_shards == 0) total_shards = 1;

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

    LARGE_INTEGER freq;
    QueryPerformanceFrequency(&freq);

    ControlMsg reg = {0};
    reg.type = MSG_REGISTER;
    reg.role = role;
    send_msg(pipe, &reg);

    RingEntry ring[RING_CAP] = {0};
    uint64_t expected_seq = shard;
    uint64_t wait_start_ms = 0;

    ControlMsg msg;
    while (recv_msg(pipe, &msg)) {
        if (msg.type == MSG_SHUTDOWN) break;
        if (msg.type != MSG_CENSOR_TASK) continue;

        if (msg.topic_seq < expected_seq) {
            uint32_t proc_us = apply_zero_copy_censor(arena, &msg, freq, sleep_ms);
            ControlMsg done = {0};
            done.type = MSG_TASK_DONE;
            done.role = role;
            done.worker_id = msg.worker_id;
            done.slot_idx = msg.slot_idx;
            done.frame_id = msg.frame_id;
            done.topic_seq = msg.topic_seq;
            done.proc_us = proc_us;
            if (!send_msg(pipe, &done)) break;
            continue;
        }

        uint64_t step = (msg.topic_seq - expected_seq) / total_shards;
        if (step >= RING_CAP) {
            uint32_t proc_us = apply_zero_copy_censor(arena, &msg, freq, sleep_ms);
            ControlMsg done = {0};
            done.type = MSG_TASK_DONE;
            done.role = role;
            done.worker_id = msg.worker_id;
            done.slot_idx = msg.slot_idx;
            done.frame_id = msg.frame_id;
            done.topic_seq = msg.topic_seq;
            done.proc_us = proc_us;
            if (!send_msg(pipe, &done)) break;
            continue;
        }

        size_t slot_pos = (size_t)(msg.topic_seq % RING_CAP);
        ring[slot_pos].valid = true;
        ring[slot_pos].msg = msg;
        if (wait_start_ms == 0) wait_start_ms = GetTickCount64();

        while (1) {
            size_t exp_pos = (size_t)(expected_seq % RING_CAP);
            if (ring[exp_pos].valid) {
                ControlMsg ready = ring[exp_pos].msg;
                ring[exp_pos].valid = false;
                uint32_t proc_us = apply_zero_copy_censor(arena, &ready, freq, sleep_ms);
                ControlMsg done = {0};
                done.type = MSG_TASK_DONE;
                done.role = role;
                done.worker_id = ready.worker_id;
                done.slot_idx = ready.slot_idx;
                done.frame_id = ready.frame_id;
                done.topic_seq = ready.topic_seq;
                done.proc_us = proc_us;
                if (!send_msg(pipe, &done)) goto exit_loop;
                expected_seq += total_shards;
                wait_start_ms = GetTickCount64();
            } else {
                uint64_t now = GetTickCount64();
                if (now - wait_start_ms >= (uint64_t)jitter_wait_ms) {
                    bool any_buffered = false;
                    for (int k = 0; k < RING_CAP; ++k) {
                        if (ring[k].valid) {
                            any_buffered = true;
                            break;
                        }
                    }
                    if (any_buffered) {
                        expected_seq += total_shards;
                        wait_start_ms = now;
                        continue;
                    }
                }
                break;
            }
        }
    }

exit_loop:
    CloseHandle(pipe);
    UnmapViewOfFile(arena);
    CloseHandle(shm_map);
    return 0;
}
