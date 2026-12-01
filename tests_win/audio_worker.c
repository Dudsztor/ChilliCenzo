#include "protocol.h"

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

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

int main(void) {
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
    reg.role = ROLE_AUDIO;
    WriteFile(pipe, &reg, sizeof(reg), &io_bytes, NULL);

    volatile uint64_t audio_energy = 0;

    while (1) {
        ControlMsg msg;
        if (!ReadFile(pipe, &msg, sizeof(msg), &io_bytes, NULL) || io_bytes != sizeof(msg)) break;
        if (msg.type == MSG_SHUTDOWN) break;
        if (msg.type != MSG_PROCESS_FRAME) continue;

        FrameSlot *slot = &arena->slots[msg.slot_idx];
        uint64_t acc = 0;
        for (uint32_t i = 0; i < slot->audio_len; i += 16) {
            acc += slot->audio_data[i];
        }
        audio_energy += acc;

        ControlMsg done = {0};
        done.type = MSG_TASK_DONE;
        done.role = ROLE_AUDIO;
        done.slot_idx = msg.slot_idx;
        done.frame_id = msg.frame_id;
        done.topic_seq = msg.topic_seq;
        WriteFile(pipe, &done, sizeof(done), &io_bytes, NULL);
    }

    CloseHandle(pipe);
    UnmapViewOfFile(arena);
    CloseHandle(shm_map);
    return 0;
}