#ifndef PROTOCOL_H
#define PROTOCOL_H

#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdint.h>

#define SHM_NAME "Local\\rtsp_kafka_shm_v1"
#define PIPE_NAME "\\\\.\\pipe\\rtsp_kafka_broker"

#define NUM_SLOTS 256
#define SLOT_VIDEO_SIZE 2097152
#define SLOT_AUDIO_SIZE 4096
#define MAX_BOXES 16
#define SHM_MAGIC 0x52545350U

#define MASK_FACE  (1U << 0)
#define MASK_TXT   (1U << 1)
#define MASK_VOICE (1U << 2)
#define MASK_ALL   (MASK_FACE | MASK_TXT | MASK_VOICE)

enum SlotState {
    SLOT_FREE = 0,
    SLOT_WRITING = 1,
    SLOT_READY = 2
};

enum RoleType {
    ROLE_PRODUCER = 1,
    ROLE_AUDIO = 2,
    ROLE_FACE_AI = 3,
    ROLE_OCR_AI = 4,
    ROLE_FACE_CENSOR = 5,
    ROLE_OCR_CENSOR = 6
};

enum MsgType {
    MSG_REGISTER = 1,
    MSG_FRAME_PUBLISHED = 2,
    MSG_PROCESS_FRAME = 3,
    MSG_AI_RESULT = 4,
    MSG_CENSOR_TASK = 5,
    MSG_TASK_DONE = 6,
    MSG_PRODUCER_EOF = 7,
    MSG_SHUTDOWN = 8
};

enum PixelFormat {
    PIX_FMT_SIM = 0,
    PIX_FMT_YUV420P = 1,
    PIX_FMT_BGR24 = 2
};

typedef struct {
    uint16_t x;
    uint16_t y;
    uint16_t w;
    uint16_t h;
} BoundingBox;

typedef struct {
    uint32_t type;
    uint32_t role;
    uint32_t worker_id;
    uint32_t slot_idx;
    uint64_t frame_id;
    uint64_t topic_seq;
    uint64_t timestamp_ns;
    uint32_t box_count;
    BoundingBox boxes[MAX_BOXES];
    uint32_t aux_metric;
    uint32_t proc_us;
    uint32_t mask_flags;
} ControlMsg;

typedef struct {
    volatile LONG state;
    volatile LONG ref_count;
    uint64_t frame_id;
    uint64_t timestamp_ns;
    uint32_t width;
    uint32_t height;
    uint32_t pix_fmt;
    uint32_t video_len;
    uint32_t audio_len;
    uint8_t video_data[SLOT_VIDEO_SIZE];
    uint8_t audio_data[SLOT_AUDIO_SIZE];
} FrameSlot;

typedef struct {
    uint32_t magic;
    uint32_t num_slots;
    volatile LONG64 total_published;
    volatile LONG64 total_dropped;
    FrameSlot slots[NUM_SLOTS];
} ShmArena;

#endif
