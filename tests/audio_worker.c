#include "protocol.h"

#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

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

static void spin_sleep_us(LARGE_INTEGER freq, int target_us) {
    if (target_us <= 0) return;
    LARGE_INTEGER t0, t1;
    QueryPerformanceCounter(&t0);
    double target_sec = (double)target_us / 1000000.0;
    while (1) {
        QueryPerformanceCounter(&t1);
        double elapsed = (double)(t1.QuadPart - t0.QuadPart) / (double)freq.QuadPart;
        if (elapsed >= target_sec) break;
    }
}

int main(int argc, char **argv) {
    int vad_us = 240;
    for (int i = 1; i < argc - 1; i += 2) {
        if (strcmp(argv[i], "--vad-us") == 0) vad_us = atoi(argv[i + 1]);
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

    LARGE_INTEGER freq;
    QueryPerformanceFrequency(&freq);

    ControlMsg reg = {0};
    reg.type = MSG_REGISTER;
    reg.role = ROLE_AUDIO;
    send_msg(pipe, &reg);

    ControlMsg msg;
    while (recv_msg(pipe, &msg)) {
        if (msg.type == MSG_SHUTDOWN) break;
        if (msg.type != MSG_PROCESS_FRAME) continue;

        LARGE_INTEGER t0, t1;
        QueryPerformanceCounter(&t0);

        uint32_t speech_detected = 0;
        if (msg.slot_idx < NUM_SLOTS) {
            FrameSlot *slot = &arena->slots[msg.slot_idx];
            spin_sleep_us(freq, vad_us);
            if (slot->pix_fmt == PIX_FMT_SIM) {
                if (slot->audio_len >= 1024 && slot->audio_data[0] >= 0x80) {
                    speech_detected = 1;
                }
            } else if (slot->audio_len >= 2) {
                const int16_t *pcm = (const int16_t *)slot->audio_data;
                uint32_t samples = slot->audio_len / 2U;
                uint64_t energy = 0;
                for (uint32_t s = 0; s < samples; ++s) {
                    int32_t v = pcm[s];
                    energy += (uint64_t)(v < 0 ? -v : v);
                }
                if (samples > 0 && (energy / samples) > 300) {
                    speech_detected = 1;
                }
            }
        }

        QueryPerformanceCounter(&t1);
        uint32_t proc_us = (uint32_t)(((t1.QuadPart - t0.QuadPart) * 1000000ULL) / (uint64_t)freq.QuadPart);

        ControlMsg done = {0};
        done.type = MSG_TASK_DONE;
        done.role = ROLE_AUDIO;
        done.worker_id = msg.worker_id;
        done.slot_idx = msg.slot_idx;
        done.frame_id = msg.frame_id;
        done.topic_seq = msg.topic_seq;
        done.timestamp_ns = msg.timestamp_ns;
        done.aux_metric = speech_detected;
        done.proc_us = proc_us;
        if (!send_msg(pipe, &done)) break;
    }

    CloseHandle(pipe);
    UnmapViewOfFile(arena);
    CloseHandle(shm_map);
    return 0;
}
