#include "protocol.h"

#include <psapi.h>
#include <tlhelp32.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define MAX_WORKERS 64
#define MAX_TRACKED_PROCS 64
#define QUEUE_CAP 1024
#define LAT_RING_CAP 2048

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
    uint64_t count;
    uint64_t proc_us_sum;
    uint32_t proc_us_min;
    uint32_t proc_us_max;
    uint32_t samples[LAT_RING_CAP];
    uint32_t sample_count;
    int q_peak;
    uint64_t q_sum;
    uint64_t q_samples;
    uint64_t q_drops;
} TopicStats;

typedef struct {
    DWORD pid;
    DWORD parent_pid;
    uint32_t role;
    char label[48];
    HANDLE hProc;
    bool initialized;
    uint64_t first_sample_ms;
    uint64_t last_sample_ms;
    uint64_t first_cpu_100ns;
    uint64_t last_cpu_100ns;
    double peak_cpu_pct;
    double avg_cpu_pct;
    double cpu_sec;
    double priv_ram_mb;
    double peak_priv_ram_mb;
    double peak_ws_mb;
} ProcTrack;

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
    TopicStats stats;
} TopicPool;

typedef struct {
    const char *profile_name;
    const char *rtsp_url;
    int width;
    int height;
    bool sim_mode;
    uint32_t mask_flags;
    int source_fps;
    int duration_sec;
    int vad_fps;
    int face_fps;
    int ocr_fps;
    int face_det_ms;
    int face_det_jitter_ms;
    int face_verify_ms;
    int face_verify_jitter_ms;
    int ocr_sleep_ms;
    int ocr_jitter_ms;
    int vad_sleep_us;
    int ort_threads;
    int censor_sleep_ms;
    int censor_jitter_wait_ms;
    int censor_workers;
    int init_face_workers;
    int init_ocr_workers;
    int scale_up_lag;
    int max_ai_workers;
    int max_face_workers;
    int det_width;
    int det_height;
    int reverify_interval;
    const char *yunet_model;
    const char *sface_model;
    const char *bob_emb;
    const char *stats_json;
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

static TopicPool g_pools[7];
static bool g_producer_started = false;
static bool g_producer_eof = false;
static uint64_t g_first_pub_ms = 0;
static uint64_t g_total_completed_refs = 0;
static uint64_t g_bob_hits = 0;
static uint64_t g_bob_verifications_skipped = 0;
static uint64_t g_vad_speech_chunks = 0;
static bool g_last_face_valid = false;
static uint64_t g_last_face_frame_id = 0;
static uint32_t g_last_face_box_count = 0;
static BoundingBox g_last_face_boxes[MAX_BOXES];

static ProcTrack g_procs[MAX_TRACKED_PROCS];
static int g_proc_count = 0;
static DWORD g_num_cpus = 1;
static int g_shm_slots_peak = 0;
static uint64_t g_shm_slots_sum = 0;
static uint64_t g_shm_slots_samples = 0;
static uint64_t g_total_video_bytes = 0;
static uint64_t g_total_audio_bytes = 0;
static double g_last_total_cpu_pct = 0.0;
static double g_last_total_priv_mb = 0.0;

static BOOL WINAPI on_ctrl(DWORD ctrl_type) {
    (void)ctrl_type;
    InterlockedExchange(&g_running, 0);
    return TRUE;
}

static int cmp_u32(const void *a, const void *b) {
    uint32_t va = *(const uint32_t *)a;
    uint32_t vb = *(const uint32_t *)b;
    return (va > vb) - (va < vb);
}

static void record_stat(TopicPool *pool, uint32_t proc_us) {
    TopicStats *st = &pool->stats;
    if (st->count == 0 || proc_us < st->proc_us_min) st->proc_us_min = proc_us;
    if (proc_us > st->proc_us_max) st->proc_us_max = proc_us;
    st->proc_us_sum += proc_us;
    st->samples[st->count % LAT_RING_CAP] = proc_us;
    if (st->sample_count < LAT_RING_CAP) st->sample_count++;
    st->count++;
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
    if (pool->q_len >= QUEUE_CAP) {
        pool->stats.q_drops++;
        return false;
    }
    pool->queue[pool->q_tail] = *item;
    pool->q_tail = (pool->q_tail + 1) % QUEUE_CAP;
    pool->q_len++;
    if (pool->q_len > pool->stats.q_peak) {
        pool->stats.q_peak = pool->q_len;
    }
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

static const char *resolve_python_exe(void) {
    if (GetFileAttributesA(".venv\\Scripts\\python.exe") != INVALID_FILE_ATTRIBUTES) {
        return ".venv\\Scripts\\python.exe";
    }
    return "python";
}

static void spawn_worker(uint32_t role) {
    if (g_worker_count >= MAX_WORKERS) return;

    const char *py = resolve_python_exe();
    char cmd[1024];
    if (role == ROLE_PRODUCER) {
        if (g_cfg.sim_mode) {
            snprintf(
                cmd, sizeof(cmd),
                "producer.exe --sim --fps %d --duration %d --width %d --height %d --mask %u",
                g_cfg.source_fps, g_cfg.duration_sec, g_cfg.width, g_cfg.height, g_cfg.mask_flags
            );
        } else {
            snprintf(
                cmd, sizeof(cmd),
                "producer.exe --rtsp \"%s\" --fps %d --duration %d --width %d --height %d --mask %u",
                g_cfg.rtsp_url, g_cfg.source_fps, g_cfg.duration_sec, g_cfg.width, g_cfg.height, g_cfg.mask_flags
            );
        }
    } else if (role == ROLE_AUDIO) {
        snprintf(cmd, sizeof(cmd), "audio_worker.exe --vad-us %d", g_cfg.vad_sleep_us);
    } else if (role == ROLE_FACE_AI) {
        snprintf(cmd, sizeof(cmd),
                 "%s ai_worker.py --role face --det-ms %d --det-jitter-ms %d --verify-ms %d --verify-jitter-ms %d --ort-threads %d --det-width %d --det-height %d --reverify-interval %d --yunet-model \"%s\" --sface-model \"%s\" --bob-emb \"%s\"%s",
                 py, g_cfg.face_det_ms, g_cfg.face_det_jitter_ms, g_cfg.face_verify_ms, g_cfg.face_verify_jitter_ms,
                 g_cfg.ort_threads, g_cfg.det_width, g_cfg.det_height, g_cfg.reverify_interval,
                 g_cfg.yunet_model, g_cfg.sface_model, g_cfg.bob_emb, g_cfg.sim_mode ? " --sim" : "");
    } else if (role == ROLE_OCR_AI) {
        snprintf(cmd, sizeof(cmd),
                 "%s ai_worker.py --role ocr --ocr-ms %d --ocr-jitter-ms %d --ort-threads %d",
                 py, g_cfg.ocr_sleep_ms, g_cfg.ocr_jitter_ms, g_cfg.ort_threads);
    } else if (role == ROLE_FACE_CENSOR || role == ROLE_OCR_CENSOR) {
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

    bool is_censor = (role == ROLE_FACE_CENSOR || role == ROLE_OCR_CENSOR);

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

    if (g_first_pub_ms == 0) g_first_pub_ms = GetTickCount64();
    record_stat(&g_pools[ROLE_PRODUCER], msg->proc_us);
    InterlockedExchange(&slot->ref_count, 1);

    uint32_t mf = msg->mask_flags ? msg->mask_flags : g_cfg.mask_flags;
    if ((mf & MASK_VOICE) && should_sample(msg->frame_id, g_cfg.source_fps, g_cfg.vad_fps)) {
        enqueue_for_topic(ROLE_AUDIO, msg->frame_id, slot_idx, msg->timestamp_ns);
    }
    if (mf & MASK_FACE) {
        if (should_sample(msg->frame_id, g_cfg.source_fps, g_cfg.face_fps)) {
            enqueue_for_topic(ROLE_FACE_AI, msg->frame_id, slot_idx, msg->timestamp_ns);
        } else if (g_last_face_valid && g_last_face_box_count > 0 && (msg->frame_id - g_last_face_frame_id) <= 4) {
            InterlockedIncrement(&slot->ref_count);
            WorkItem item = {0};
            item.frame_id = msg->frame_id;
            item.topic_seq = g_pools[ROLE_FACE_AI].seq_counter++;
            item.timestamp_ns = msg->timestamp_ns;
            item.slot_idx = slot_idx;
            item.box_count = g_last_face_box_count;
            memcpy(item.boxes, g_last_face_boxes, sizeof(item.boxes));
            if (!queue_push(&g_pools[ROLE_FACE_CENSOR], &item)) {
                release_slot_ref(slot_idx);
            } else {
                dispatch_pool(ROLE_FACE_CENSOR);
            }
        }
    }
    if ((mf & MASK_TXT) && should_sample(msg->frame_id, g_cfg.source_fps, g_cfg.ocr_fps)) {
        enqueue_for_topic(ROLE_OCR_AI, msg->frame_id, slot_idx, msg->timestamp_ns);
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
        if (w->role >= ROLE_PRODUCER && w->role <= ROLE_OCR_CENSOR) {
            if (g_pools[w->role].pending_spawns > 0) {
                g_pools[w->role].pending_spawns--;
            }
            if (w->role >= ROLE_AUDIO) {
                dispatch_pool(w->role);
            }
        }
    } else if (msg->type == MSG_FRAME_PUBLISHED) {
        handle_frame_published(msg);
    } else if (msg->type == MSG_AI_RESULT) {
        w->busy = false;
        if (w->role >= ROLE_AUDIO && w->role <= ROLE_OCR_CENSOR) {
            record_stat(&g_pools[w->role], msg->proc_us);
        }
        uint32_t target_censor = 0;
        if (w->role == ROLE_FACE_AI) {
            target_censor = ROLE_FACE_CENSOR;
            uint32_t bob_found = (msg->aux_metric >> 16) & 0xFFFFU;
            uint32_t skipped = msg->aux_metric & 0xFFFFU;
            g_bob_hits += bob_found;
            g_bob_verifications_skipped += skipped;
            g_last_face_valid = true;
            g_last_face_frame_id = msg->frame_id;
            g_last_face_box_count = msg->box_count <= MAX_BOXES ? msg->box_count : MAX_BOXES;
            memcpy(g_last_face_boxes, msg->boxes, sizeof(g_last_face_boxes));
        } else if (w->role == ROLE_OCR_AI) {
            target_censor = ROLE_OCR_CENSOR;
        }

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
        if (w->role >= ROLE_AUDIO && w->role <= ROLE_OCR_CENSOR) {
            record_stat(&g_pools[w->role], msg->proc_us);
        }
        if (w->role == ROLE_AUDIO) {
            w->busy = false;
            if (msg->aux_metric > 0) g_vad_speech_chunks++;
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
    if (role >= ROLE_AUDIO && role <= ROLE_OCR_CENSOR) {
        dispatch_pool(role);
    }
}

static bool are_initial_workers_ready(void) {
    for (int r = ROLE_AUDIO; r <= ROLE_OCR_CENSOR; ++r) {
        if (g_pools[r].pending_spawns > 0) return false;
    }
    return true;
}

static void autoscale_tick(void) {
    if (!g_producer_started) return;

    uint32_t ai_roles[2] = {ROLE_FACE_AI, ROLE_OCR_AI};
    for (int r = 0; r < 2; ++r) {
        uint32_t role = ai_roles[r];
        TopicPool *pool = &g_pools[role];
        int active = count_pool_workers(role);
        int total_in_flight = active + pool->pending_spawns;

        if (!g_producer_eof && pool->q_len >= pool->scale_up_lag && total_in_flight < pool->max_workers) {
            spawn_worker(role);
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
    if (!g_producer_started || !g_producer_eof) return false;
    for (int r = ROLE_AUDIO; r <= ROLE_OCR_CENSOR; ++r) {
        if (g_pools[r].q_len > 0) return false;
    }
    for (int i = 0; i < NUM_SLOTS; ++i) {
        if (InterlockedCompareExchange(&g_arena->slots[i].state, SLOT_FREE, SLOT_FREE) != SLOT_FREE) {
            return false;
        }
    }
    return true;
}

static uint32_t parse_mask_flags(const char *arg) {
    uint32_t m = 0;
    if (strstr(arg, "face")) m |= MASK_FACE;
    if (strstr(arg, "txt")) m |= MASK_TXT;
    if (strstr(arg, "voice")) m |= MASK_VOICE;
    return m ? m : MASK_ALL;
}

static void apply_profile(const char *prof) {
    g_cfg.profile_name = prof;
    if (strcmp(prof, "minimal") == 0) {
        g_cfg.width = 426;
        g_cfg.height = 240;
        g_cfg.source_fps = 15;
        g_cfg.vad_fps = 15;
        g_cfg.face_fps = 5;
        g_cfg.ocr_fps = 2;
    } else if (strcmp(prof, "lite") == 0) {
        g_cfg.width = 640;
        g_cfg.height = 360;
        g_cfg.source_fps = 30;
        g_cfg.vad_fps = 30;
        g_cfg.face_fps = 10;
        g_cfg.ocr_fps = 5;
    } else if (strcmp(prof, "balanced") == 0) {
        g_cfg.width = 960;
        g_cfg.height = 540;
        g_cfg.source_fps = 30;
        g_cfg.vad_fps = 30;
        g_cfg.face_fps = 15;
        g_cfg.ocr_fps = 10;
    } else {
        g_cfg.profile_name = "full";
        g_cfg.width = 1280;
        g_cfg.height = 720;
        g_cfg.source_fps = 60;
        g_cfg.vad_fps = 31;
        g_cfg.face_fps = 30;
        g_cfg.ocr_fps = 20;
    }
}

static void parse_args(int argc, char **argv) {
    apply_profile("full");
    g_cfg.rtsp_url = "rtsp://127.0.0.1:8554/live";
    g_cfg.sim_mode = false;
    g_cfg.mask_flags = MASK_ALL;
    g_cfg.duration_sec = 15;
    g_cfg.face_det_ms = 10;
    g_cfg.face_det_jitter_ms = 3;
    g_cfg.face_verify_ms = 9;
    g_cfg.face_verify_jitter_ms = 3;
    g_cfg.ocr_sleep_ms = 28;
    g_cfg.ocr_jitter_ms = 10;
    g_cfg.vad_sleep_us = 240;
    g_cfg.ort_threads = 2;
    g_cfg.censor_sleep_ms = 0;
    g_cfg.censor_jitter_wait_ms = 150;
    g_cfg.censor_workers = 1;
    g_cfg.init_face_workers = 1;
    g_cfg.init_ocr_workers = 1;
    g_cfg.scale_up_lag = 5;
    g_cfg.max_ai_workers = 2;
    g_cfg.max_face_workers = 1;
    g_cfg.det_width = 640;
    g_cfg.det_height = 360;
    g_cfg.reverify_interval = 15;
    g_cfg.yunet_model = "data\\tests\\models\\face_detection_yunet_2023mar.onnx";
    g_cfg.sface_model = "data\\tests\\models\\face_recognition_sface_2021dec.onnx";
    g_cfg.bob_emb = "data\\tests\\bob_embedding.npy";

    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--profile") == 0 && i + 1 < argc) {
            apply_profile(argv[++i]);
        }
    }

    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--sim") == 0) g_cfg.sim_mode = true;
        else if (strcmp(argv[i], "--rtsp") == 0 && i + 1 < argc) g_cfg.rtsp_url = argv[++i];
        else if (strcmp(argv[i], "--width") == 0 && i + 1 < argc) g_cfg.width = atoi(argv[++i]);
        else if (strcmp(argv[i], "--height") == 0 && i + 1 < argc) g_cfg.height = atoi(argv[++i]);
        else if (strcmp(argv[i], "--mask") == 0 && i + 1 < argc) g_cfg.mask_flags = parse_mask_flags(argv[++i]);
        else if (strcmp(argv[i], "--source-fps") == 0 && i + 1 < argc) g_cfg.source_fps = atoi(argv[++i]);
        else if (strcmp(argv[i], "--duration") == 0 && i + 1 < argc) g_cfg.duration_sec = atoi(argv[++i]);
        else if (strcmp(argv[i], "--vad-fps") == 0 && i + 1 < argc) g_cfg.vad_fps = atoi(argv[++i]);
        else if (strcmp(argv[i], "--face-fps") == 0 && i + 1 < argc) g_cfg.face_fps = atoi(argv[++i]);
        else if (strcmp(argv[i], "--ocr-fps") == 0 && i + 1 < argc) g_cfg.ocr_fps = atoi(argv[++i]);
        else if (strcmp(argv[i], "--face-det-ms") == 0 && i + 1 < argc) g_cfg.face_det_ms = atoi(argv[++i]);
        else if (strcmp(argv[i], "--face-det-jitter-ms") == 0 && i + 1 < argc) g_cfg.face_det_jitter_ms = atoi(argv[++i]);
        else if (strcmp(argv[i], "--face-verify-ms") == 0 && i + 1 < argc) g_cfg.face_verify_ms = atoi(argv[++i]);
        else if (strcmp(argv[i], "--face-verify-jitter-ms") == 0 && i + 1 < argc) g_cfg.face_verify_jitter_ms = atoi(argv[++i]);
        else if (strcmp(argv[i], "--ocr-sleep-ms") == 0 && i + 1 < argc) g_cfg.ocr_sleep_ms = atoi(argv[++i]);
        else if (strcmp(argv[i], "--ocr-jitter-ms") == 0 && i + 1 < argc) g_cfg.ocr_jitter_ms = atoi(argv[++i]);
        else if (strcmp(argv[i], "--vad-us") == 0 && i + 1 < argc) g_cfg.vad_sleep_us = atoi(argv[++i]);
        else if (strcmp(argv[i], "--ort-threads") == 0 && i + 1 < argc) g_cfg.ort_threads = atoi(argv[++i]);
        else if (strcmp(argv[i], "--censor-sleep-ms") == 0 && i + 1 < argc) g_cfg.censor_sleep_ms = atoi(argv[++i]);
        else if (strcmp(argv[i], "--censor-workers") == 0 && i + 1 < argc) g_cfg.censor_workers = atoi(argv[++i]);
        else if (strcmp(argv[i], "--init-face-workers") == 0 && i + 1 < argc) g_cfg.init_face_workers = atoi(argv[++i]);
        else if (strcmp(argv[i], "--init-ocr-workers") == 0 && i + 1 < argc) g_cfg.init_ocr_workers = atoi(argv[++i]);
        else if (strcmp(argv[i], "--scale-up-lag") == 0 && i + 1 < argc) g_cfg.scale_up_lag = atoi(argv[++i]);
        else if (strcmp(argv[i], "--max-workers") == 0 && i + 1 < argc) g_cfg.max_ai_workers = atoi(argv[++i]);
        else if (strcmp(argv[i], "--max-face-workers") == 0 && i + 1 < argc) g_cfg.max_face_workers = atoi(argv[++i]);
        else if (strcmp(argv[i], "--det-width") == 0 && i + 1 < argc) g_cfg.det_width = atoi(argv[++i]);
        else if (strcmp(argv[i], "--det-height") == 0 && i + 1 < argc) g_cfg.det_height = atoi(argv[++i]);
        else if (strcmp(argv[i], "--reverify-interval") == 0 && i + 1 < argc) g_cfg.reverify_interval = atoi(argv[++i]);
        else if (strcmp(argv[i], "--yunet-model") == 0 && i + 1 < argc) g_cfg.yunet_model = argv[++i];
        else if (strcmp(argv[i], "--sface-model") == 0 && i + 1 < argc) g_cfg.sface_model = argv[++i];
        else if (strcmp(argv[i], "--bob-emb") == 0 && i + 1 < argc) g_cfg.bob_emb = argv[++i];
    }

    if (g_cfg.init_face_workers < 1) g_cfg.init_face_workers = 1;
    if (g_cfg.init_ocr_workers < 1) g_cfg.init_ocr_workers = 1;
    if (g_cfg.ort_threads < 1) g_cfg.ort_threads = 1;
    if (g_cfg.max_face_workers < g_cfg.init_face_workers) g_cfg.max_face_workers = g_cfg.init_face_workers;
    if (g_cfg.max_ai_workers < g_cfg.init_ocr_workers) g_cfg.max_ai_workers = g_cfg.init_ocr_workers;
    if (g_cfg.max_ai_workers > 16) g_cfg.max_ai_workers = 16;
    if (g_cfg.scale_up_lag < 1) g_cfg.scale_up_lag = 1;
}

static void print_bottleneck_report(double elapsed_sec, LONG64 dropped) {
    printf("\n=== BOTTLENECK REPORT (elapsed=%.2fs, profile=%s, res=%dx%d, mode=%s) ===\n",
           elapsed_sec, g_cfg.profile_name, g_cfg.width, g_cfg.height,
           g_cfg.sim_mode ? "SIM" : "RTSP");
    printf("%-14s | %9s | %9s | %7s | %7s | %7s | %5s | %5s | %s\n",
           "Stage", "TargetFPS", "ActualFPS", "Avg(ms)", "P95(ms)", "Max(ms)", "QPeak", "Drops", "Status");
    printf("---------------+-----------+-----------+---------+---------+---------+-------+-------+--------------------------\n");

    uint32_t roles[6] = {
        ROLE_PRODUCER, ROLE_AUDIO, ROLE_FACE_AI, ROLE_OCR_AI, ROLE_FACE_CENSOR, ROLE_OCR_CENSOR
    };
    for (int i = 0; i < 6; ++i) {
        TopicPool *p = &g_pools[roles[i]];
        TopicStats *st = &p->stats;
        double target_fps = (double)p->target_fps;
        if (roles[i] == ROLE_FACE_CENSOR) target_fps = (double)g_cfg.face_fps;
        if (roles[i] == ROLE_OCR_CENSOR) target_fps = (double)g_cfg.ocr_fps;

        double actual_fps = (elapsed_sec > 0.01) ? ((double)st->count / elapsed_sec) : 0.0;
        double avg_ms = st->count ? ((double)st->proc_us_sum / (double)st->count) / 1000.0 : 0.0;
        double max_ms = st->count ? ((double)st->proc_us_max / 1000.0) : 0.0;
        double p95_ms = 0.0;

        if (st->sample_count > 0) {
            uint32_t tmp[LAT_RING_CAP];
            memcpy(tmp, st->samples, st->sample_count * sizeof(uint32_t));
            qsort(tmp, st->sample_count, sizeof(uint32_t), cmp_u32);
            uint32_t p95_idx = (uint32_t)(0.95 * (double)(st->sample_count - 1));
            p95_ms = (double)tmp[p95_idx] / 1000.0;
        }

        const char *verdict = "OK (wyrabia)";
        if (st->count == 0 && target_fps > 0.0) {
            verdict = "IDLE / NO_DATA";
        } else if (st->q_drops > 0 || (roles[i] == ROLE_PRODUCER && dropped > 0)) {
            verdict = "BOTTLENECK (DROPS!)";
        } else if (target_fps > 0.0 && actual_fps < target_fps * 0.90) {
            verdict = "BOTTLENECK (NIE WYRABIA)";
        } else if (st->q_peak >= QUEUE_CAP / 2) {
            verdict = "WARN (HIGH QUEUE)";
        }

        printf("%-14s | %9.1f | %9.1f | %7.2f | %7.2f | %7.2f | %5d | %5llu | %s\n",
               p->name, target_fps, actual_fps, avg_ms, p95_ms, max_ms,
               st->q_peak, (unsigned long long)(roles[i] == ROLE_PRODUCER ? (uint64_t)dropped : st->q_drops),
               verdict);
    }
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
    g_pools[ROLE_PRODUCER] = (TopicPool){.role = ROLE_PRODUCER, .name = "producer", .target_fps = g_cfg.source_fps};
    g_pools[ROLE_AUDIO] = (TopicPool){.role = ROLE_AUDIO, .name = "silero_vad", .target_fps = g_cfg.vad_fps, .min_workers = 1, .max_workers = 1, .scale_up_lag = 999};
    g_pools[ROLE_FACE_AI] = (TopicPool){.role = ROLE_FACE_AI, .name = "yunet_sface", .target_fps = g_cfg.face_fps, .min_workers = g_cfg.init_face_workers, .max_workers = g_cfg.max_face_workers, .scale_up_lag = g_cfg.scale_up_lag};
    g_pools[ROLE_OCR_AI] = (TopicPool){.role = ROLE_OCR_AI, .name = "rapidocr_all", .target_fps = g_cfg.ocr_fps, .min_workers = g_cfg.init_ocr_workers, .max_workers = g_cfg.max_ai_workers, .scale_up_lag = g_cfg.scale_up_lag};
    g_pools[ROLE_FACE_CENSOR] = (TopicPool){.role = ROLE_FACE_CENSOR, .name = "censor_face", .min_workers = g_cfg.censor_workers, .max_workers = g_cfg.censor_workers};
    g_pools[ROLE_OCR_CENSOR] = (TopicPool){.role = ROLE_OCR_CENSOR, .name = "censor_ocr", .min_workers = g_cfg.censor_workers, .max_workers = g_cfg.censor_workers};

    g_iocp = CreateIoCompletionPort(INVALID_HANDLE_VALUE, NULL, 0, 1);
    if (!g_iocp) return 1;

    int initial_pipe_slots = g_cfg.init_face_workers + g_cfg.init_ocr_workers + (g_cfg.censor_workers * 2) + 8;
    for (int i = 0; i < initial_pipe_slots; ++i) {
        start_accept_pipe();
    }

    printf("[BROKER] Pre-warming pipeline (profile=%s, %dx%d@%dfps, source=%s, ort_threads=%d)...\n",
           g_cfg.profile_name, g_cfg.width, g_cfg.height, g_cfg.source_fps,
           g_cfg.sim_mode ? "SIM" : g_cfg.rtsp_url, g_cfg.ort_threads);
    fflush(stdout);

    spawn_worker(ROLE_AUDIO);
    for (int i = 0; i < g_cfg.init_face_workers; ++i) spawn_worker(ROLE_FACE_AI);
    for (int i = 0; i < g_cfg.init_ocr_workers; ++i) spawn_worker(ROLE_OCR_AI);
    for (int i = 0; i < g_cfg.censor_workers; ++i) {
        spawn_worker(ROLE_FACE_CENSOR);
        spawn_worker(ROLE_OCR_CENSOR);
    }

    uint64_t boot_ms = GetTickCount64();
    uint64_t stream_start_ms = 0;
    uint64_t last_autoscale_ms = boot_ms;
    uint64_t last_log_ms = boot_ms;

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

        if (!g_producer_started) {
            if (are_initial_workers_ready() || (now_ms - boot_ms >= 15000)) {
                g_producer_started = true;
                stream_start_ms = now_ms;
                last_log_ms = now_ms;
                last_autoscale_ms = now_ms;
                printf("[BROKER] Warmup complete in %llu ms (%d workers ready). Starting %s stream...\n",
                       (unsigned long long)(now_ms - boot_ms), g_worker_count,
                       g_cfg.sim_mode ? "SIM" : "RTSP");
                fflush(stdout);
                spawn_worker(ROLE_PRODUCER);
            }
        } else {
            if (now_ms - last_autoscale_ms >= 100) {
                last_autoscale_ms = now_ms;
                autoscale_tick();
            }

            if (now_ms - last_log_ms >= 1000) {
                last_log_ms = now_ms;
                LONG64 pub = InterlockedCompareExchange64(&g_arena->total_published, 0, 0);
                LONG64 drp = InterlockedCompareExchange64(&g_arena->total_dropped, 0, 0);
                printf("[BROKER %llus] pub=%lld drop=%lld | workers(face=%d, ocr=%d) | lag(face=%d, ocr=%d, vad=%d) | bob_hits=%llu (skipped_sface=%llu) | speech=%llu\n",
                       (unsigned long long)((now_ms - stream_start_ms) / 1000),
                       (long long)pub,
                       (long long)drp,
                       count_pool_workers(ROLE_FACE_AI),
                       count_pool_workers(ROLE_OCR_AI),
                       g_pools[ROLE_FACE_AI].q_len,
                       g_pools[ROLE_OCR_AI].q_len,
                       g_pools[ROLE_AUDIO].q_len,
                       (unsigned long long)g_bob_hits,
                       (unsigned long long)g_bob_verifications_skipped,
                       (unsigned long long)g_vad_speech_chunks);
                fflush(stdout);
            }

            if (all_pipelines_drained()) break;
        }
    }

    uint64_t end_ms = GetTickCount64();
    uint64_t ref_start_ms = g_first_pub_ms > 0 ? g_first_pub_ms : stream_start_ms;
    double elapsed_sec = ref_start_ms > 0 ? ((double)(end_ms - ref_start_ms) / 1000.0) : 0.0;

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

    LONG64 total_pub = InterlockedCompareExchange64(&g_arena->total_published, 0, 0);
    LONG64 total_drp = InterlockedCompareExchange64(&g_arena->total_dropped, 0, 0);

    printf("\n=== SUMMARY ===\n");
    printf("SHM Arena: %.2f MB (%d slots x 2 MB video)\n",
           (double)sizeof(ShmArena) / (1024.0 * 1024.0), NUM_SLOTS);
    printf("Published: %lld | Dropped: %lld | Completed tasks: %llu\n",
           (long long)total_pub,
           (long long)total_drp,
           (unsigned long long)g_total_completed_refs);
    printf("Bob early-exit hits: %llu | Saved SFace inferences: %llu | Silero VAD speech chunks: %llu\n",
           (unsigned long long)g_bob_hits,
           (unsigned long long)g_bob_verifications_skipped,
           (unsigned long long)g_vad_speech_chunks);
    uint32_t summary_roles[5] = {
        ROLE_AUDIO, ROLE_FACE_AI, ROLE_OCR_AI, ROLE_FACE_CENSOR, ROLE_OCR_CENSOR
    };
    for (int i = 0; i < 5; ++i) {
        TopicPool *p = &g_pools[summary_roles[i]];
        printf("Topic %-14s | seq=%llu | spawned=%llu | scaled_down=%llu\n",
               p->name,
               (unsigned long long)p->seq_counter,
               (unsigned long long)p->spawned_total,
               (unsigned long long)p->scaled_down_total);
    }

    print_bottleneck_report(elapsed_sec, total_drp);

    CloseHandle(g_iocp);
    UnmapViewOfFile(g_arena);
    CloseHandle(g_shm_map);
    return 0;
}
