import argparse
from concurrent.futures import ThreadPoolExecutor
import ctypes
from ctypes import wintypes
import gc
import mmap
import random
import sys
import time

SHM_TAG = "Local\\rtsp_kafka_shm_v1"
PIPE_NAME = "\\\\.\\pipe\\rtsp_kafka_broker"

NUM_SLOTS = 256
SLOT_VIDEO_SIZE = 65536
SLOT_AUDIO_SIZE = 4096
MAX_BOXES = 8

ROLE_FACE_AI = 3
ROLE_OCR_AI = 4
ROLE_PLATE_AI = 5

MSG_REGISTER = 1
MSG_PROCESS_FRAME = 3
MSG_AI_RESULT = 4
MSG_SHUTDOWN = 8

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
PIPE_READMODE_MESSAGE = 0x00000002
ERROR_PIPE_BUSY = 231
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

kernel32.CreateFileW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.LPVOID,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.HANDLE,
]
kernel32.CreateFileW.restype = wintypes.HANDLE

kernel32.WaitNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
kernel32.WaitNamedPipeW.restype = wintypes.BOOL

kernel32.SetNamedPipeHandleState.argtypes = [
    wintypes.HANDLE,
    ctypes.POINTER(wintypes.DWORD),
    ctypes.POINTER(wintypes.DWORD),
    ctypes.POINTER(wintypes.DWORD),
]
kernel32.SetNamedPipeHandleState.restype = wintypes.BOOL

kernel32.ReadFile.argtypes = [
    wintypes.HANDLE,
    wintypes.LPVOID,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    wintypes.LPVOID,
]
kernel32.ReadFile.restype = wintypes.BOOL

kernel32.WriteFile.argtypes = [
    wintypes.HANDLE,
    wintypes.LPCVOID,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    wintypes.LPVOID,
]
kernel32.WriteFile.restype = wintypes.BOOL

kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL


class BoundingBox(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_uint16),
        ("y", ctypes.c_uint16),
        ("w", ctypes.c_uint16),
        ("h", ctypes.c_uint16),
    ]


class ControlMsg(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_uint32),
        ("role", ctypes.c_uint32),
        ("worker_id", ctypes.c_uint32),
        ("slot_idx", ctypes.c_uint32),
        ("frame_id", ctypes.c_uint64),
        ("topic_seq", ctypes.c_uint64),
        ("timestamp_ns", ctypes.c_uint64),
        ("box_count", ctypes.c_uint32),
        ("boxes", BoundingBox * MAX_BOXES),
        ("reserved", ctypes.c_uint32),
    ]


class FrameSlot(ctypes.Structure):
    _fields_ = [
        ("state", ctypes.c_int32),
        ("ref_count", ctypes.c_int32),
        ("frame_id", ctypes.c_uint64),
        ("timestamp_ns", ctypes.c_uint64),
        ("width", ctypes.c_uint32),
        ("height", ctypes.c_uint32),
        ("video_len", ctypes.c_uint32),
        ("audio_len", ctypes.c_uint32),
        ("video_data", ctypes.c_uint8 * SLOT_VIDEO_SIZE),
        ("audio_data", ctypes.c_uint8 * SLOT_AUDIO_SIZE),
    ]


class ShmArena(ctypes.Structure):
    _fields_ = [
        ("magic", ctypes.c_uint32),
        ("num_slots", ctypes.c_uint32),
        ("total_published", ctypes.c_int64),
        ("total_dropped", ctypes.c_int64),
        ("slots", FrameSlot * NUM_SLOTS),
    ]


def connect_broker_pipe(timeout_sec: float = 5.0):
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        handle = kernel32.CreateFileW(
            PIPE_NAME,
            GENERIC_READ | GENERIC_WRITE,
            0,
            None,
            OPEN_EXISTING,
            0,
            None,
        )
        if handle != INVALID_HANDLE_VALUE:
            mode = wintypes.DWORD(PIPE_READMODE_MESSAGE)
            kernel32.SetNamedPipeHandleState(handle, ctypes.byref(mode), None, None)
            return handle
        err = ctypes.get_last_error()
        if err != ERROR_PIPE_BUSY:
            time.sleep(0.01)
            continue
        kernel32.WaitNamedPipeW(PIPE_NAME, 250)
    return INVALID_HANDLE_VALUE


def pipe_write_msg(handle, msg: ControlMsg) -> bool:
    if handle == INVALID_HANDLE_VALUE:
        return False
    written = wintypes.DWORD(0)
    ok = kernel32.WriteFile(
        handle,
        ctypes.byref(msg),
        ctypes.sizeof(ControlMsg),
        ctypes.byref(written),
        None,
    )
    return bool(ok) and written.value == ctypes.sizeof(ControlMsg)


def pipe_read_msg(handle):
    if handle == INVALID_HANDLE_VALUE:
        return None
    msg = ControlMsg()
    read_bytes = wintypes.DWORD(0)
    ok = kernel32.ReadFile(
        handle,
        ctypes.byref(msg),
        ctypes.sizeof(ControlMsg),
        ctypes.byref(read_bytes),
        None,
    )
    if not ok or read_bytes.value != ctypes.sizeof(ControlMsg):
        return None
    return msg


def infer_face_yolo(slot: FrameSlot, sleep_ms: float, jitter_ms: float):
    delay = max(0.0, (sleep_ms + random.uniform(-jitter_ms, jitter_ms)) / 1000.0)
    time.sleep(delay)
    first_byte = slot.video_data[0]
    if first_byte % 3 == 0:
        return []
    return [BoundingBox(x=32, y=24, w=48, h=48)]


def infer_ocr_pii(slot: FrameSlot, sleep_ms: float, jitter_ms: float):
    delay = max(0.0, (sleep_ms + random.uniform(-jitter_ms, jitter_ms)) / 1000.0)
    time.sleep(delay)
    sample = slot.video_data[16]
    is_pii = (sample % 2 == 1)
    if not is_pii:
        return []
    return [BoundingBox(x=10, y=180, w=120, h=24)]


def infer_plate_tile(tile_bytes: bytes, base_x: int, base_y: int, tile_sleep: float):
    time.sleep(tile_sleep)
    if sum(tile_bytes[:16]) % 2 == 0:
        return BoundingBox(x=base_x, y=base_y, w=64, h=20)
    return None


def infer_plate_mt(slot: FrameSlot, pool: ThreadPoolExecutor, threads: int, sleep_ms: float, jitter_ms: float):
    total_delay = max(0.0, (sleep_ms + random.uniform(-jitter_ms, jitter_ms)) / 1000.0)
    tile_sleep = total_delay / max(1, threads)
    raw = bytes(slot.video_data[:256])
    chunk = len(raw) // max(1, threads)
    futures = []
    for t in range(threads):
        sub = raw[t * chunk : (t + 1) * chunk]
        futures.append(pool.submit(infer_plate_tile, sub, 20 + t * 16, 200, tile_sleep))
    boxes = []
    for f in futures:
        res = f.result()
        if res is not None and len(boxes) < MAX_BOXES:
            boxes.append(res)
    return boxes


def process_single_frame(arena: ShmArena, msg: ControlMsg, args, pool):
    if msg.slot_idx >= NUM_SLOTS:
        return []
    slot = arena.slots[msg.slot_idx]
    if args.role == "face":
        return infer_face_yolo(slot, args.sleep_ms, args.jitter_ms)
    if args.role == "ocr":
        return infer_ocr_pii(slot, args.sleep_ms, args.jitter_ms)
    return infer_plate_mt(slot, pool, args.threads, args.sleep_ms, args.jitter_ms)


def safe_cleanup(pipe, pool, arena_ref, mm):
    if pool is not None:
        try:
            pool.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
    if pipe != INVALID_HANDLE_VALUE:
        try:
            kernel32.CloseHandle(pipe)
        except Exception:
            pass
    arena_ref.clear()
    gc.collect()
    if mm is not None:
        try:
            mm.close()
        except BufferError:
            gc.collect()
            try:
                mm.close()
            except Exception:
                pass
        except Exception:
            pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--role", required=True, choices=["face", "ocr", "plate"])
    parser.add_argument("--sleep-ms", type=float, default=30.0)
    parser.add_argument("--jitter-ms", type=float, default=15.0)
    parser.add_argument("--threads", type=int, default=4)
    args = parser.parse_args()

    role_map = {
        "face": ROLE_FACE_AI,
        "ocr": ROLE_OCR_AI,
        "plate": ROLE_PLATE_AI,
    }
    role_id = role_map[args.role]

    mm = None
    arena_ref = []
    pipe = INVALID_HANDLE_VALUE
    pool = None

    try:
        mm = mmap.mmap(-1, ctypes.sizeof(ShmArena), tagname=SHM_TAG, access=mmap.ACCESS_WRITE)
        arena_ref.append(ShmArena.from_buffer(mm))

        pipe = connect_broker_pipe()
        if pipe == INVALID_HANDLE_VALUE:
            return 1

        reg = ControlMsg()
        reg.type = MSG_REGISTER
        reg.role = role_id
        if not pipe_write_msg(pipe, reg):
            return 1

        if args.role == "plate":
            pool = ThreadPoolExecutor(max_workers=args.threads)

        while True:
            msg = pipe_read_msg(pipe)
            if msg is None:
                break
            if msg.type == MSG_SHUTDOWN:
                break
            if msg.type != MSG_PROCESS_FRAME:
                continue

            boxes = process_single_frame(arena_ref[0], msg, args, pool)

            out = ControlMsg()
            out.type = MSG_AI_RESULT
            out.role = role_id
            out.worker_id = msg.worker_id
            out.slot_idx = msg.slot_idx
            out.frame_id = msg.frame_id
            out.topic_seq = msg.topic_seq
            out.timestamp_ns = msg.timestamp_ns
            out.box_count = min(len(boxes), MAX_BOXES)
            for i in range(out.box_count):
                out.boxes[i] = boxes[i]

            if not pipe_write_msg(pipe, out):
                break
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        print(f"[AI_WORKER {args.role}] error: {exc}", file=sys.stderr)
        return 1
    finally:
        safe_cleanup(pipe, pool, arena_ref, mm)

    return 0


if __name__ == "__main__":
    sys.exit(main())