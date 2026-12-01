#include "protocol.h"

#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define MAX_WORKERS 256
#define QUEUE_CAP 1024

enum IoOpType {
    OP_ACCEPT = 1,
    OP_READ = 2,
    OP_WRITE = 3
};

typedef struct {
    OVERLAPPED ov;
    int op;
    HANDLE pipe;
    uint64_t conn_id;
    ControlMsg msg;
} IoContext;

typedef struct {
    uint64_t frame_id;
    uint64_t topic_seq;
    uint64_t timestamp_ns;
    uint32_t slot_idx;
    uint32_t box_count;
    BoundingBox boxes[MAX_BOXES];
} WorkItem;

typedef struct {
    uint64_t conn_id;
    HANDLE pipe;
    uint32_t role;
    uint32_t worker_id;
    bool busy;
    uint32_t current_slot;
    uint64_t processed;
    uint32_t idle_ticks;
} WorkerConn;

typedef struct {
    uint32_t role;
    const char *name;
    int target_fps;
    int min_workers;
    int max_workers;
    int scale_up_lag;
    int pending_spawns;
    uint64_t seq_counter;
    uint64_t spawned_total;
    uint64_t scaled_down_total;
    WorkItem queue[QUEUE_CAP];
    int q_head;
    int q_tail;
    int q_len;
    int rr_cursor;
} TopicPool;

typedef struct {
    int source_fps;
    int duration_sec;
    int audio_fps;
    int face_fps;
    int ocr_fps;
    int plate_fps;
    int face_sleep_ms;
    int face_jitter_ms;
    int ocr_sleep_ms;
    int ocr_jitter_ms;
    int plate_sleep_ms;
    int plate_jitter_ms;
    int plate_threads;
    int censor_sleep_ms;
    int censor_jitter_wait_ms;
    int censor_workers;
    int scale_up_lag;
    int max_ai_workers;
} SimConfig;

static volatile LONG g_running = 1;
static HANDLE g_iocp = NULL;
static HANDLE g_shm_map = NULL;
static ShmArena *g_arena = NULL;
static WorkerConn g_workers[MAX_WORKERS];
static int g_worker_count = 0;
static uint32_t g_next_worker_id = 1;
static uint64_t g_next_conn_id = 1;
static SimConfig g_cfg;

static TopicPool g_pools[9];
static bool g_producer_eof = false;
static uint64_t g_total_completed_refs = 0;

static BOOL WINAPI on_ctrl(DWORD ctrl_type) {
    (void)ctrl_type;
    InterlockedExchange(&g_running, 0);
    return TRUE;
}

static bool should_sample(uint64_t frame_id, int source_fps, int target_fps) {
    if (target_fps <= 0 || source_fps <= 0) return false;
    if (target_fps >= source_fps) return true;
    if (frame_id == 0) return true;
    uint64_t prev = ((frame_id - 1) * (uint64_t)target_fps) / (uint64_t)source_fps;
    uint64_t curr = (frame_id * (uint64_t)target_fps) / (uint64_t)source_fps;
    return curr != prev;
}

static void release_slot_ref(uint32_t slot_idx) {
    if (slot_idx >= NUM_SLOTS) return;
    FrameSlot *slot = &g_arena->slots[slot_idx];
    LONG rem = InterlockedDecrement(&slot->ref_count);
    g_total_completed_refs++;
    if (rem == 0) {
        InterlockedExchange(&slot->state, SLOT_FREE);
    }
}

static bool queue_push(TopicPool *pool, const WorkItem *item) {
    if (pool->q_len >= QUEUE_CAP) return false;
    pool->queue[pool->q_tail] = *item;
    pool->q_tail = (pool->q_tail + 1) % QUEUE_CAP;
    pool->q_len++;
    return true;
}

static bool queue_pop(TopicPool *pool, WorkItem *out) {
    if (pool->q_len == 0) return false;
    *out = pool->queue[pool->q_head];
    pool->q_head = (pool->q_head + 1) % QUEUE_CAP;
    pool->q_len--;
    return true;
}

static int count_pool_workers(uint32_t role) {
    int count = 0;
    for (int i = 0; i < g_worker_count; ++i) {
        if (g_workers[i].role == role) count++;
    }
    return count;
}

static int find_worker_by_conn(uint64_t conn_id) {
    for (int i = 0; i < g_worker_count; ++i) {
        if (g_workers[i].conn_id == conn_id) return i;
    }
    return -1;
}

static bool send_control_msg(HANDLE pipe, uint64_t conn_id, const ControlMsg *msg) {
    IoContext *ctx = (IoContext *)calloc(1, sizeof(IoContext));
    if (!ctx) return false;
    ctx->op = OP_WRITE;
    ctx->pipe = pipe;
    ctx->conn_id = conn_id;
    ctx->msg = *msg;

    BOOL ok = WriteFile(pipe, &ctx->msg, sizeof(ControlMsg), NULL, &ctx->ov);
    if (!ok && GetLastError() != ERROR_IO_PENDING) {
        free(ctx);
        return false;
    }
    return true;
}

static bool post_read(HANDLE pipe, uint64_t conn_id) {
    IoContext *ctx = (IoContext *)calloc(1, sizeof(IoContext));
    if (!ctx) return false;
    ctx->op = OP_READ;
    ctx->pipe = pipe;
    ctx->conn_id = conn_id;

    BOOL ok = ReadFile(pipe, &ctx->msg, sizeof(ControlMsg), NULL, &ctx->ov);
    if (!ok && GetLastError() != ERROR_IO_PENDING) {
        free(ctx);
        return false;
    }
    return true;
}

static bool start_accept_pipe(void) {
    HANDLE pipe = CreateNamedPipeA(
        PIPE_NAME,
        PIPE_ACCESS_DUPLEX | FILE_FLAG_OVERLAPPED,
        PIPE_TYPE_MESSAGE | PIPE_READMODE_MESSAGE | PIPE_WAIT,
        PIPE_UNLIMITED_INSTANCES,
        65536,
        65536,
        0,
        NULL
    );
    if (pipe == INVALID_HANDLE_VALUE) return false;

    if (!CreateIoCompletionPort(pipe, g_iocp, 0, 0)) {
        CloseHandle(pipe);
        return false;
    }

    IoContext *ctx = (IoContext *)calloc(1, sizeof(IoContext));
    if (!ctx) {
        CloseHandle(pipe);
        return false;
    }
    ctx->op = OP_ACCEPT;
    ctx->pipe = pipe;

    BOOL ok = ConnectNamedPipe(pipe, &ctx->ov);
    if (!ok) {
        DWORD err = GetLastError();
        if (err == ERROR_PIPE_CONNECTED) {
            PostQueuedCompletionStatus(g_iocp, 0, 0, &ctx->ov);
        } else if (err != ERROR_IO_PENDING) {
            CloseHandle(pipe);
            free(ctx);
            return false;
        }
    }
    return true;
}

static void spawn_worker(uint32_t role) {
    if (g_worker_count >= MAX_WORKERS) return;

    char cmd[512];
    if (role == ROLE_PRODUCER) {
        snprintf(cmd, sizeof(cmd), "producer.exe --fps %d --duration %d",
                 g_cfg.source_fps, g_cfg.duration_sec);
    } else if (role == ROLE_AUDIO) {
        snprintf(cmd, sizeof(cmd), "audio_worker.exe");
    } else if (role == ROLE_FACE_AI) {
        snprintf(cmd, sizeof(cmd), "python ai_worker.py --role face --sleep-ms %d --jitter-ms %d",
                 g_cfg.face_sleep_ms, g_cfg.face_jitter_ms);
    } else if (role == ROLE_OCR_AI) {
        snprintf(cmd, sizeof(cmd), "python ai_worker.py --role ocr --sleep-ms %d --jitter-ms %d",
                 g_cfg.ocr_sleep_ms, g_cfg.ocr_jitter_ms);
    } else if (role == ROLE_PLATE_AI) {
        snprintf(cmd, sizeof(cmd), "python ai_worker.py --role plate --sleep-ms %d --jitter-ms %d --threads %d",
                 g_cfg.plate_sleep_ms, g_cfg.plate_jitter_ms, g_cfg.plate_threads);
    } else if (role == ROLE_FACE_CENSOR || role == ROLE_PII_CENSOR || role == ROLE_PLATE_CENSOR) {
        int shard = count_pool_workers(role) + g_pools[role].pending_spawns;
        snprintf(cmd, sizeof(cmd),
                 "censor_worker.exe --role %u --sleep-ms %d --jitter-wait-ms %d --shard %d --total-shards %d",
                 role, g_cfg.censor_sleep_ms, g_cfg.censor_jitter_wait_ms, shard, g_cfg.censor_workers);
    } else {
        return;
    }

    STARTUPINFOA si = {0};
    si.cb = sizeof(si);
    PROCESS_INFORMATION pi = {0};

    if (CreateProcessA(NULL, cmd, NULL, NULL, FALSE, 0, NULL, NULL, &si, &pi)) {
        CloseHandle(pi.hThread);
        CloseHandle(pi.hProcess);
        g_pools[role].spawned_total++;
        g_pools[role].pending_spawns++;
    }
}

static void dispatch_pool(uint32_t role) {
    TopicPool *pool = &g_pools[role];
    if (pool->q_len == 0 || g_worker_count == 0) return;

    bool is_censor = (role == ROLE_FACE_CENSOR || role == ROLE_PII_CENSOR || role == ROLE_PLATE_CENSOR);

    if (is_censor) {
        WorkerConn *censors[MAX_WORKERS];
        int c_count = 0;
        for (int i = 0; i < g_worker_count; ++i) {
            if (g_workers[i].role == role) censors[c_count++] = &g_workers[i];
        }
        if (c_count == 0) return;
        while (pool->q_len > 0) {
            WorkItem item;
            queue_pop(pool, &item);
            int target = (int)(item.topic_seq % (uint64_t)c_count);
            ControlMsg out = {0};
            out.type = MSG_CENSOR_TASK;
            out.role = role;
            out.worker_id = censors[target]->worker_id;
            out.slot_idx = item.slot_idx;
            out.frame_id = item.frame_id;
            out.topic_seq = item.topic_seq;
            out.timestamp_ns = item.timestamp_ns;
            out.box_count = item.box_count;
            memcpy(out.boxes, item.boxes, sizeof(out.boxes));
            if (!send_control_msg(censors[target]->pipe, censors[target]->conn_id, &out)) {
                release_slot_ref(item.slot_idx);
            } else {
                censors[target]->processed++;
            }
        }
        return;
    }

    int checked = 0;
    while (pool->q_len > 0 && checked < g_worker_count) {
        int idx = (pool->rr_cursor + checked) % g_worker_count;
        WorkerConn *w = &g_workers[idx];
        if (w->role == role && !w->busy) {
            WorkItem item;
            queue_pop(pool, &item);
            ControlMsg out = {0};
            out.type = MSG_PROCESS_FRAME;
            out.role = role;
            out.worker_id = w->worker_id;
            out.slot_idx = item.slot_idx;
            out.frame_id = item.frame_id;
            out.topic_seq = item.topic_seq;
            out.timestamp_ns = item.timestamp_ns;
            if (!send_control_msg(w->pipe, w->conn_id, &out)) {
                release_slot_ref(item.slot_idx);
            } else {
                w->busy = true;
                w->current_slot = item.slot_idx;
                w->idle_ticks = 0;
                w->processed++;
            }
            pool->rr_cursor = (idx + 1) % g_worker_count;
            checked = 0;
        } else {
            checked++;
        }
    }
}

static void enqueue_for_topic(uint32_t role, uint64_t frame_id, uint32_t slot_idx, uint64_t ts) {
    TopicPool *pool = &g_pools[role];
    FrameSlot *slot = &g_arena->slots[slot_idx];
    InterlockedIncrement(&slot->ref_count);

    WorkItem item = {0};
    item.frame_id = frame_id;
    item.topic_seq = pool->seq_counter++;
    item.timestamp_ns = ts;
    item.slot_idx = slot_idx;

    if (!queue_push(pool, &item)) {
        release_slot_ref(slot_idx);
        InterlockedIncrement64(&g_arena->total_dropped);
        return;
    }
    dispatch_pool(role);
}

static void handle_frame_published(const ControlMsg *msg) {
    uint32_t slot_idx = msg->slot_idx;
    if (slot_idx >= NUM_SLOTS) return;
    FrameSlot *slot = &g_arena->slots[slot_idx];

    InterlockedExchange(&slot->ref_count, 1);

    if (should_sample(msg->frame_id, g_cfg.source_fps, g_cfg.audio_fps)) {
        enqueue_for_topic(ROLE_AUDIO, msg->frame_id, slot_idx, msg->timestamp_ns);
    }
    if (should_sample(msg->frame_id, g_cfg.source_fps, g_cfg.face_fps)) {
        enqueue_for_topic(ROLE_FACE_AI, msg->frame_id, slot_idx, msg->timestamp_ns);
    }
    if (should_sample(msg->frame_id, g_cfg.source_fps, g_cfg.ocr_fps)) {
        enqueue_for_topic(ROLE_OCR_AI, msg->frame_id, slot_idx, msg->timestamp_ns);
    }
    if (should_sample(msg->frame_id, g_cfg.source_fps, g_cfg.plate_fps)) {
        enqueue_for_topic(ROLE_PLATE_AI, msg->frame_id, slot_idx, msg->timestamp_ns);
    }

    if (InterlockedDecrement(&slot->ref_count) == 0) {
        InterlockedExchange(&slot->state, SLOT_FREE);
    }
}

static void handle_worker_msg(WorkerConn *w, const ControlMsg *msg) {
    if (msg->type == MSG_REGISTER) {
        w->role = msg->role;
        w->worker_id = g_next_worker_id++;
        w->busy = false;
        if (w->role >= ROLE_AUDIO && w->role <= ROLE_PLATE_CENSOR) {
            if (g_pools[w->role].pending_spawns > 0) {
                g_pools[w->role].pending_spawns--;
            }
            dispatch_pool(w->role);
        }
    } else if (msg->type == MSG_FRAME_PUBLISHED) {
        handle_frame_published(msg);
    } else if (msg->type == MSG_AI_RESULT) {
        w->busy = false;
        uint32_t target_censor = 0;
        if (w->role == ROLE_FACE_AI) target_censor = ROLE_FACE_CENSOR;
        else if (w->role == ROLE_OCR_AI) target_censor = ROLE_PII_CENSOR;
        else if (w->role == ROLE_PLATE_AI) target_censor = ROLE_PLATE_CENSOR;

        if (target_censor != 0) {
            WorkItem item = {0};
            item.frame_id = msg->frame_id;
            item.topic_seq = msg->topic_seq;
            item.timestamp_ns = msg->timestamp_ns;
            item.slot_idx = msg->slot_idx;
            item.box_count = msg->box_count;
            memcpy(item.boxes, msg->boxes, sizeof(item.boxes));
            if (!queue_push(&g_pools[target_censor], &item)) {
                release_slot_ref(msg->slot_idx);
            } else {
                dispatch_pool(target_censor);
            }
        } else {
            release_slot_ref(msg->slot_idx);
        }
        dispatch_pool(w->role);
    } else if (msg->type == MSG_TASK_DONE) {
        if (w->role == ROLE_AUDIO) {
            w->busy = false;
            dispatch_pool(ROLE_AUDIO);
        }
        release_slot_ref(msg->slot_idx);
    } else if (msg->type == MSG_PRODUCER_EOF) {
        g_producer_eof = true;
    }
}

static void remove_worker(int idx) {
    WorkerConn *w = &g_workers[idx];
    if (w->busy) {
        release_slot_ref(w->current_slot);
    }
    DisconnectNamedPipe(w->pipe);
    CloseHandle(w->pipe);
    uint32_t role = w->role;
    g_workers[idx] = g_workers[g_worker_count - 1];
    g_worker_count--;
    if (role >= ROLE_AUDIO && role <= ROLE_PLATE_CENSOR) {
        dispatch_pool(role);
    }
}

static void autoscale_tick(void) {
    uint32_t ai_roles[3] = {ROLE_FACE_AI, ROLE_OCR_AI, ROLE_PLATE_AI};
    for (int r = 0; r < 3; ++r) {
        uint32_t role = ai_roles[r];
        TopicPool *pool = &g_pools[role];
        int active = count_pool_workers(role);
        int total_in_flight = active + pool->pending_spawns;

        if (pool->q_len >= pool->scale_up_lag && total_in_flight < pool->max_workers) {
            int desired = pool->q_len / pool->scale_up_lag;
            int to_spawn = desired - total_in_flight;
            if (to_spawn < 1) to_spawn = 1;
            if (to_spawn > 4) to_spawn = 4;
            if (total_in_flight + to_spawn > pool->max_workers) {
                to_spawn = pool->max_workers - total_in_flight;
            }
            for (int s = 0; s < to_spawn; ++s) {
                spawn_worker(role);
            }
        } else if (pool->q_len == 0 && active > pool->min_workers) {
            for (int i = 0; i < g_worker_count; ++i) {
                if (g_workers[i].role == role && !g_workers[i].busy) {
                    g_workers[i].idle_ticks++;
                    if (g_workers[i].idle_ticks >= 20) {
                        ControlMsg bye = {0};
                        bye.type = MSG_SHUTDOWN;
                        send_control_msg(g_workers[i].pipe, g_workers[i].conn_id, &bye);
                        pool->scaled_down_total++;
                        g_workers[i].idle_ticks = 0;
                        break;
                    }
                }
            }
        }
    }
}

static bool all_pipelines_drained(void) {
    if (!g_producer_eof) return false;
    for (int r = ROLE_AUDIO; r <= ROLE_PLATE_CENSOR; ++r) {
        if (g_pools[r].q_len > 0) return false;
    }
    for (int i = 0; i < NUM_SLOTS; ++i) {
        if (InterlockedCompareExchange(&g_arena->slots[i].state, SLOT_FREE, SLOT_FREE) != SLOT_FREE) {
            return false;
        }
    }
    return true;
}

static void parse_args(int argc, char **argv) {
    g_cfg.source_fps = 60;
    g_cfg.duration_sec = 8;
    g_cfg.audio_fps = 60;
    g_cfg.face_fps = 20;
    g_cfg.ocr_fps = 10;
    g_cfg.plate_fps = 30;
    g_cfg.face_sleep_ms = 35;
    g_cfg.face_jitter_ms = 25;
    g_cfg.ocr_sleep_ms = 60;
    g_cfg.ocr_jitter_ms = 40;
    g_cfg.plate_sleep_ms = 25;
    g_cfg.plate_jitter_ms = 15;
    g_cfg.plate_threads = 4;
    g_cfg.censor_sleep_ms = 2;
    g_cfg.censor_jitter_wait_ms = 120;
    g_cfg.censor_workers = 1;
    g_cfg.scale_up_lag = 4;
    g_cfg.max_ai_workers = 6;

    for (int i = 1; i < argc - 1; i += 2) {
        if (strcmp(argv[i], "--source-fps") == 0) g_cfg.source_fps = atoi(argv[i + 1]);
        else if (strcmp(argv[i], "--duration") == 0) g_cfg.duration_sec = atoi(argv[i + 1]);
        else if (strcmp(argv[i], "--audio-fps") == 0) g_cfg.audio_fps = atoi(argv[i + 1]);
        else if (strcmp(argv[i], "--face-fps") == 0) g_cfg.face_fps = atoi(argv[i + 1]);
        else if (strcmp(argv[i], "--ocr-fps") == 0) g_cfg.ocr_fps = atoi(argv[i + 1]);
        else if (strcmp(argv[i], "--plate-fps") == 0) g_cfg.plate_fps = atoi(argv[i + 1]);
        else if (strcmp(argv[i], "--face-sleep-ms") == 0) g_cfg.face_sleep_ms = atoi(argv[i + 1]);
        else if (strcmp(argv[i], "--face-jitter-ms") == 0) g_cfg.face_jitter_ms = atoi(argv[i + 1]);
        else if (strcmp(argv[i], "--ocr-sleep-ms") == 0) g_cfg.ocr_sleep_ms = atoi(argv[i + 1]);
        else if (strcmp(argv[i], "--ocr-jitter-ms") == 0) g_cfg.ocr_jitter_ms = atoi(argv[i + 1]);
        else if (strcmp(argv[i], "--plate-sleep-ms") == 0) g_cfg.plate_sleep_ms = atoi(argv[i + 1]);
        else if (strcmp(argv[i], "--plate-jitter-ms") == 0) g_cfg.plate_jitter_ms = atoi(argv[i + 1]);
        else if (strcmp(argv[i], "--plate-threads") == 0) g_cfg.plate_threads = atoi(argv[i + 1]);
        else if (strcmp(argv[i], "--censor-sleep-ms") == 0) g_cfg.censor_sleep_ms = atoi(argv[i + 1]);
        else if (strcmp(argv[i], "--censor-workers") == 0) g_cfg.censor_workers = atoi(argv[i + 1]);
        else if (strcmp(argv[i], "--scale-up-lag") == 0) g_cfg.scale_up_lag = atoi(argv[i + 1]);
        else if (strcmp(argv[i], "--max-workers") == 0) g_cfg.max_ai_workers = atoi(argv[i + 1]);
    }
    if (g_cfg.max_ai_workers > 64) g_cfg.max_ai_workers = 64;
    if (g_cfg.scale_up_lag < 1) g_cfg.scale_up_lag = 1;
}

int main(int argc, char **argv) {
    parse_args(argc, argv);
    SetConsoleCtrlHandler(on_ctrl, TRUE);

    DWORD size_high = (DWORD)((uint64_t)sizeof(ShmArena) >> 32);
    DWORD size_low = (DWORD)((uint64_t)sizeof(ShmArena) & 0xFFFFFFFFULL);

    g_shm_map = CreateFileMappingA(INVALID_HANDLE_VALUE, NULL, PAGE_READWRITE, size_high, size_low, SHM_NAME);
    if (!g_shm_map) return 1;

    g_arena = (ShmArena *)MapViewOfFile(g_shm_map, FILE_MAP_ALL_ACCESS, 0, 0, sizeof(ShmArena));
    if (!g_arena) {
        CloseHandle(g_shm_map);
        return 1;
    }
    VirtualLock(g_arena, sizeof(ShmArena));

    memset(g_arena, 0, sizeof(ShmArena));
    g_arena->magic = SHM_MAGIC;
    g_arena->num_slots = NUM_SLOTS;

    memset(g_pools, 0, sizeof(g_pools));
    g_pools[ROLE_AUDIO] = (TopicPool){.role = ROLE_AUDIO, .name = "audio_extract", .target_fps = g_cfg.audio_fps, .min_workers = 1, .max_workers = 1, .scale_up_lag = 999};
    g_pools[ROLE_FACE_AI] = (TopicPool){.role = ROLE_FACE_AI, .name = "yolo_face", .target_fps = g_cfg.face_fps, .min_workers = 1, .max_workers = g_cfg.max_ai_workers, .scale_up_lag = g_cfg.scale_up_lag};
    g_pools[ROLE_OCR_AI] = (TopicPool){.role = ROLE_OCR_AI, .name = "ocr_pii", .target_fps = g_cfg.ocr_fps, .min_workers = 1, .max_workers = g_cfg.max_ai_workers, .scale_up_lag = g_cfg.scale_up_lag};
    g_pools[ROLE_PLATE_AI] = (TopicPool){.role = ROLE_PLATE_AI, .name = "plate_mt", .target_fps = g_cfg.plate_fps, .min_workers = 1, .max_workers = g_cfg.max_ai_workers, .scale_up_lag = g_cfg.scale_up_lag};
    g_pools[ROLE_FACE_CENSOR] = (TopicPool){.role = ROLE_FACE_CENSOR, .name = "censor_face", .min_workers = g_cfg.censor_workers, .max_workers = g_cfg.censor_workers};
    g_pools[ROLE_PII_CENSOR] = (TopicPool){.role = ROLE_PII_CENSOR, .name = "censor_pii", .min_workers = g_cfg.censor_workers, .max_workers = g_cfg.censor_workers};
    g_pools[ROLE_PLATE_CENSOR] = (TopicPool){.role = ROLE_PLATE_CENSOR, .name = "censor_plate", .min_workers = g_cfg.censor_workers, .max_workers = g_cfg.censor_workers};

    g_iocp = CreateIoCompletionPort(INVALID_HANDLE_VALUE, NULL, 0, 1);
    if (!g_iocp) return 1;

    for (int i = 0; i < 8; ++i) {
        start_accept_pipe();
    }

    spawn_worker(ROLE_AUDIO);
    spawn_worker(ROLE_FACE_AI);
    spawn_worker(ROLE_OCR_AI);
    spawn_worker(ROLE_PLATE_AI);
    for (int i = 0; i < g_cfg.censor_workers; ++i) {
        spawn_worker(ROLE_FACE_CENSOR);
        spawn_worker(ROLE_PII_CENSOR);
        spawn_worker(ROLE_PLATE_CENSOR);
    }
    Sleep(300);
    spawn_worker(ROLE_PRODUCER);

    uint64_t start_ms = GetTickCount64();
    uint64_t last_autoscale_ms = start_ms;
    uint64_t last_log_ms = start_ms;

    while (InterlockedCompareExchange(&g_running, 1, 1) == 1) {
        DWORD bytes = 0;
        ULONG_PTR key = 0;
        LPOVERLAPPED ov = NULL;

        BOOL ok = GetQueuedCompletionStatus(g_iocp, &bytes, &key, &ov, 50);
        if (ov != NULL) {
            IoContext *ctx = (IoContext *)ov;
            if (ctx->op == OP_ACCEPT) {
                if (ok && g_worker_count < MAX_WORKERS) {
                    uint64_t cid = g_next_conn_id++;
                    g_workers[g_worker_count] = (WorkerConn){
                        .conn_id = cid,
                        .pipe = ctx->pipe,
                        .busy = false
                    };
                    g_worker_count++;
                    if (!post_read(ctx->pipe, cid)) {
                        remove_worker(g_worker_count - 1);
                    }
                } else {
                    CloseHandle(ctx->pipe);
                }
                free(ctx);
                start_accept_pipe();
            } else if (ctx->op == OP_READ) {
                int idx = find_worker_by_conn(ctx->conn_id);
                if (idx >= 0) {
                    if (!ok || bytes != sizeof(ControlMsg)) {
                        remove_worker(idx);
                    } else {
                        handle_worker_msg(&g_workers[idx], &ctx->msg);
                        int refreshed = find_worker_by_conn(ctx->conn_id);
                        if (refreshed >= 0) {
                            if (!post_read(g_workers[refreshed].pipe, ctx->conn_id)) {
                                remove_worker(refreshed);
                            }
                        }
                    }
                }
                free(ctx);
            } else if (ctx->op == OP_WRITE) {
                if (!ok) {
                    int idx = find_worker_by_conn(ctx->conn_id);
                    if (idx >= 0) remove_worker(idx);
                }
                free(ctx);
            }
        }

        uint64_t now_ms = GetTickCount64();
        if (now_ms - last_autoscale_ms >= 100) {
            last_autoscale_ms = now_ms;
            autoscale_tick();
        }

        if (now_ms - last_log_ms >= 1000) {
            last_log_ms = now_ms;
            LONG64 pub = InterlockedCompareExchange64(&g_arena->total_published, 0, 0);
            LONG64 drp = InterlockedCompareExchange64(&g_arena->total_dropped, 0, 0);
            printf("[BROKER %llus] pub=%lld drop=%lld | workers(face=%d, ocr=%d, plate=%d) | lag(face=%d, ocr=%d, plate=%d) | censor_lag(face=%d, pii=%d, plate=%d)\n",
                   (unsigned long long)((now_ms - start_ms) / 1000),
                   (long long)pub,
                   (long long)drp,
                   count_pool_workers(ROLE_FACE_AI),
                   count_pool_workers(ROLE_OCR_AI),
                   count_pool_workers(ROLE_PLATE_AI),
                   g_pools[ROLE_FACE_AI].q_len,
                   g_pools[ROLE_OCR_AI].q_len,
                   g_pools[ROLE_PLATE_AI].q_len,
                   g_pools[ROLE_FACE_CENSOR].q_len,
                   g_pools[ROLE_PII_CENSOR].q_len,
                   g_pools[ROLE_PLATE_CENSOR].q_len);
            fflush(stdout);
        }

        if (all_pipelines_drained()) break;
    }

    ControlMsg shutdown_msg = {0};
    shutdown_msg.type = MSG_SHUTDOWN;
    for (int i = 0; i < g_worker_count; ++i) {
        send_control_msg(g_workers[i].pipe, g_workers[i].conn_id, &shutdown_msg);
    }

    Sleep(250);
    for (int i = 0; i < g_worker_count; ++i) {
        DisconnectNamedPipe(g_workers[i].pipe);
        CloseHandle(g_workers[i].pipe);
    }

    printf("\n=== SUMMARY ===\n");
    printf("Published frames: %lld | Dropped: %lld | Completed tasks: %llu\n",
           (long long)InterlockedCompareExchange64(&g_arena->total_published, 0, 0),
           (long long)InterlockedCompareExchange64(&g_arena->total_dropped, 0, 0),
           (unsigned long long)g_total_completed_refs);
    uint32_t summary_roles[7] = {
        ROLE_AUDIO, ROLE_FACE_AI, ROLE_OCR_AI, ROLE_PLATE_AI,
        ROLE_FACE_CENSOR, ROLE_PII_CENSOR, ROLE_PLATE_CENSOR
    };
    for (int i = 0; i < 7; ++i) {
        TopicPool *p = &g_pools[summary_roles[i]];
        printf("Topic %-14s | seq=%llu | spawned=%llu | scaled_down=%llu\n",
               p->name,
               (unsigned long long)p->seq_counter,
               (unsigned long long)p->spawned_total,
               (unsigned long long)p->scaled_down_total);
    }

    CloseHandle(g_iocp);
    UnmapViewOfFile(g_arena);
    CloseHandle(g_shm_map);
    return 0;
}