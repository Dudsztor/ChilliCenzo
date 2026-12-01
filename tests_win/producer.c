#include "protocol.h"

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint64_t now_ns(void) {
    static LARGE_INTEGER freq = {0};
    if (freq.QuadPart == 0) QueryPerformanceFrequency(&freq);
    LARGE_INTEGER cnt;
    QueryPerformanceCounter(&cnt);
    return (uint64_t)((cnt.QuadPart * 1000000000ULL) / (uint64_t)freq.QuadPart);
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

int main(int argc, char **argv) {
    int fps = 60;
    int duration = 8;

    for (int i = 1; i < argc - 1; i += 2) {
        if (strcmp(argv[i], "--fps") == 0) fps = atoi(argv[i + 1]);
        else if (strcmp(argv[i], "--duration") == 0) duration = atoi(argv[i + 1]);
    }

    HANDLE shm_map = OpenFileMappingA(FILE_MAP_ALL_ACCESS, FALSE, SHM_NAME);
    if (!shm_map) return 1;
    ShmArena *arena = (ShmArena *)MapViewOfFile(shm_map, FILE_MAP_ALL_ACCESS, 0, 0, sizeof(ShmArena));
    if (!arena) {
        CloseHandle(shm_map);
        return 1;
    }

    HANDLE pipe = connect_broker_pipe();
    DWORD written = 0;

    ControlMsg reg = {0};
    reg.type = MSG_REGISTER;
    reg.role = ROLE_PRODUCER;
    WriteFile(pipe, &reg, sizeof(reg), &written, NULL);

    uint64_t total_frames = (uint64_t)fps * (uint64_t)duration;
    uint64_t interval_ns = 1000000000ULL / (uint64_t)(fps > 0 ? fps : 1);
    uint64_t next_tick = now_ns();
    uint32_t cursor = 0;

    for (uint64_t frame_id = 0; frame_id < total_frames; ++frame_id) {
        uint32_t chosen = NUM_SLOTS;
        for (uint32_t probe = 0; probe < NUM_SLOTS; ++probe) {
            uint32_t idx = (cursor + probe) % NUM_SLOTS;
            if (InterlockedCompareExchange(&arena->slots[idx].state, SLOT_WRITING, SLOT_FREE) == SLOT_FREE) {
                chosen = idx;
                cursor = (idx + 1) % NUM_SLOTS;
                break;
            }
        }

        if (chosen == NUM_SLOTS) {
            InterlockedIncrement64(&arena->total_dropped);
        } else {
            FrameSlot *slot = &arena->slots[chosen];
            uint64_t ts = now_ns();
            slot->frame_id = frame_id;
            slot->timestamp_ns = ts;
            slot->width = 256;
            slot->height = 256;
            slot->video_len = SLOT_VIDEO_SIZE;
            slot->audio_len = SLOT_AUDIO_SIZE;
            memset(slot->video_data, (int)(frame_id & 0xFF), 1024);
            memset(slot->audio_data, (int)((frame_id * 7) & 0xFF), 256);

            InterlockedExchange(&slot->state, SLOT_READY);
            InterlockedIncrement64(&arena->total_published);

            ControlMsg pub = {0};
            pub.type = MSG_FRAME_PUBLISHED;
            pub.role = ROLE_PRODUCER;
            pub.slot_idx = chosen;
            pub.frame_id = frame_id;
            pub.timestamp_ns = ts;
            WriteFile(pipe, &pub, sizeof(pub), &written, NULL);
        }

        next_tick += interval_ns;
        uint64_t now = now_ns();
        if (next_tick > now) {
            uint64_t wait_ns = next_tick - now;
            if (wait_ns >= 2000000ULL) {
                Sleep((DWORD)((wait_ns - 1000000ULL) / 1000000ULL));
            }
            while (now_ns() < next_tick) {
                YieldProcessor();
            }
        }
    }

    ControlMsg eof = {0};
    eof.type = MSG_PRODUCER_EOF;
    eof.role = ROLE_PRODUCER;
    WriteFile(pipe, &eof, sizeof(eof), &written, NULL);

    CloseHandle(pipe);
    UnmapViewOfFile(arena);
    CloseHandle(shm_map);
    return 0;
}