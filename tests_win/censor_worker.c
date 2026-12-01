#include "protocol.h"

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define REORDER_WIN 128

typedef struct {
    bool valid;
    uint64_t arrival_ms;
    ControlMsg msg;
} ReorderEntry;

static uint64_t now_ms(void) {
    return GetTickCount64();
}

static HANDLE connect_broker_pipe(void) {
    while (1) {
        HANDLE pipe = CreateFileA(
            PIPE_NAME,
            GENERIC_READ | GENERIC_WRITE,
            0,
            NULL,
            OPEN_EXISTING,
            0,
            NULL
        );
        if (pipe != INVALID_HANDLE_VALUE) {
            DWORD mode = PIPE_READMODE_MESSAGE;
            SetNamedPipeHandleState(pipe, &mode, NULL, NULL);
            return pipe;
        }
        if (GetLastError() != ERROR_PIPE_BUSY) {
            Sleep(10);
            continue;
        }
        WaitNamedPipeA(PIPE_NAME, 1000);
    }
}

static void apply_censor(ShmArena *arena, const ControlMsg *msg, int sleep_ms) {
    FrameSlot *slot = &arena->slots[msg->slot_idx];
    for (uint32_t b = 0; b < msg->box_count && b < MAX_BOXES; ++b) {
        BoundingBox box = msg->boxes[b];
        for (uint16_t y = box.y; y < box.y + box.h && y < slot->height; ++y) {
            uint32_t row_off = (uint32_t)y * slot->width;
            for (uint16_t x = box.x; x < box.x + box.w && x < slot->width; ++x) {
                uint32_t idx = row_off + x;
                if (idx < slot->video_len) {
                    slot->video_data[idx] = 0x00;
                }
            }
        }
    }
    if (sleep_ms > 0) {
        Sleep((DWORD)sleep_ms);
    }
}

int main(int argc, char **argv) {
    uint32_t role = ROLE_FACE_CENSOR;
    int sleep_ms = 2;
    int jitter_wait_ms = 120;
    uint64_t shard = 0;
    uint64_t total_shards = 1;

    for (int i = 1; i < argc - 1; i += 2) {
        if (strcmp(argv[i], "--role") == 0) role = (uint32_t)atoi(argv[i + 1]);
        else if (strcmp(argv[i], "--sleep-ms") == 0) sleep_ms = atoi(argv[i + 1]);
        else if (strcmp(argv[i], "--jitter-wait-ms") == 0) jitter_wait_ms = atoi(argv[i + 1]);
        else if (strcmp(argv[i], "--shard") == 0) shard = (uint64_t)_atoi64(argv[i + 1]);
        else if (strcmp(argv[i], "--total-shards") == 0) total_shards = (uint64_t)_atoi64(argv[i + 1]);
    }

    HANDLE shm_map = OpenFileMappingA(FILE_MAP_ALL_ACCESS, FALSE, SHM_NAME);
    if (!shm_map) return 1;
    ShmArena *arena = (ShmArena *)MapViewOfFile(shm_map, FILE_MAP_ALL_ACCESS, 0, 0, sizeof(ShmArena));
    if (!arena) {
        CloseHandle(shm_map);
        return 1;
    }

    HANDLE pipe = connect_broker_pipe();
    DWORD io_bytes = 0;

    ControlMsg reg = {0};
    reg.type = MSG_REGISTER;
    reg.role = role;
    WriteFile(pipe, &reg, sizeof(reg), &io_bytes, NULL);

    ReorderEntry ring[REORDER_WIN] = {0};
    uint64_t expected_seq = shard;
    uint64_t reordered_count = 0;
    uint64_t censored_frames = 0;

    while (1) {
        ControlMsg msg;
        if (!ReadFile(pipe, &msg, sizeof(msg), &io_bytes, NULL) || io_bytes != sizeof(msg)) break;
        if (msg.type == MSG_SHUTDOWN) break;
        if (msg.type != MSG_CENSOR_TASK) continue;

        if (msg.topic_seq < expected_seq) {
            apply_censor(arena, &msg, sleep_ms);
            if (msg.box_count > 0) censored_frames++;
            ControlMsg done = {0};
            done.type = MSG_TASK_DONE;
            done.role = role;
            done.slot_idx = msg.slot_idx;
            done.frame_id = msg.frame_id;
            done.topic_seq = msg.topic_seq;
            WriteFile(pipe, &done, sizeof(done), &io_bytes, NULL);
            continue;
        }

        if (msg.topic_seq > expected_seq) {
            reordered_count++;
        }

        uint64_t step_idx = (msg.topic_seq - shard) / total_shards;
        uint32_t pos = (uint32_t)(step_idx % REORDER_WIN);

        if (ring[pos].valid) {
            apply_censor(arena, &ring[pos].msg, sleep_ms);
            ControlMsg done = {0};
            done.type = MSG_TASK_DONE;
            done.role = role;
            done.slot_idx = ring[pos].msg.slot_idx;
            done.frame_id = ring[pos].msg.frame_id;
            done.topic_seq = ring[pos].msg.topic_seq;
            WriteFile(pipe, &done, sizeof(done), &io_bytes, NULL);
            ring[pos].valid = false;
        }

        ring[pos].valid = true;
        ring[pos].arrival_ms = now_ms();
        ring[pos].msg = msg;

        while (1) {
            uint64_t exp_step = (expected_seq - shard) / total_shards;
            uint32_t exp_pos = (uint32_t)(exp_step % REORDER_WIN);
            if (ring[exp_pos].valid && ring[exp_pos].msg.topic_seq == expected_seq) {
                apply_censor(arena, &ring[exp_pos].msg, sleep_ms);
                if (ring[exp_pos].msg.box_count > 0) censored_frames++;
                ControlMsg done = {0};
                done.type = MSG_TASK_DONE;
                done.role = role;
                done.slot_idx = ring[exp_pos].msg.slot_idx;
                done.frame_id = ring[exp_pos].msg.frame_id;
                done.topic_seq = ring[exp_pos].msg.topic_seq;
                WriteFile(pipe, &done, sizeof(done), &io_bytes, NULL);
                ring[exp_pos].valid = false;
                expected_seq += total_shards;
            } else {
                uint64_t oldest_ms = UINT64_MAX;
                for (int k = 0; k < REORDER_WIN; ++k) {
                    if (ring[k].valid && ring[k].arrival_ms < oldest_ms) {
                        oldest_ms = ring[k].arrival_ms;
                    }
                }
                if (oldest_ms != UINT64_MAX && (now_ms() - oldest_ms) > (uint64_t)jitter_wait_ms) {
                    expected_seq += total_shards;
                } else {
                    break;
                }
            }
        }
    }

    for (int k = 0; k < REORDER_WIN; ++k) {
        if (ring[k].valid) {
            apply_censor(arena, &ring[k].msg, 0);
            ControlMsg done = {0};
            done.type = MSG_TASK_DONE;
            done.role = role;
            done.slot_idx = ring[k].msg.slot_idx;
            done.frame_id = ring[k].msg.frame_id;
            WriteFile(pipe, &done, sizeof(done), &io_bytes, NULL);
        }
    }

    printf("[CENSOR role=%u shard=%llu] censored=%llu out_of_order_buffered=%llu\n",
           role,
           (unsigned long long)shard,
           (unsigned long long)censored_frames,
           (unsigned long long)reordered_count);
    fflush(stdout);

    CloseHandle(pipe);
    UnmapViewOfFile(arena);
    CloseHandle(shm_map);
    return 0;
}