import argparse
import ctypes
from ctypes import wintypes
import gc
import mmap
import os
import random
import sys
import time
import cv2
import numpy as np

SHM_TAG = "Local\\rtsp_kafka_shm_v1"
PIPE_NAME = "\\\\.\\pipe\\rtsp_kafka_broker"

NUM_SLOTS = 256
SLOT_VIDEO_SIZE = 2097152
SLOT_AUDIO_SIZE = 4096
MAX_BOXES = 16

ROLE_FACE_AI = 3
ROLE_OCR_AI = 4

MSG_REGISTER = 1
MSG_PROCESS_FRAME = 3
MSG_AI_RESULT = 4
MSG_SHUTDOWN = 8

PIX_FMT_SIM = 0
PIX_FMT_YUV420P = 1
PIX_FMT_BGR24 = 2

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
        ("aux_metric", ctypes.c_uint32),
        ("proc_us", ctypes.c_uint32),
        ("mask_flags", ctypes.c_uint32),
    ]


class FrameSlot(ctypes.Structure):
    _fields_ = [
        ("state", ctypes.c_int32),
        ("ref_count", ctypes.c_int32),
        ("frame_id", ctypes.c_uint64),
        ("timestamp_ns", ctypes.c_uint64),
        ("width", ctypes.c_uint32),
        ("height", ctypes.c_uint32),
        ("pix_fmt", ctypes.c_uint32),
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


class FaceTracker:
    def __init__(self, iou_thresh: float = 0.18, max_lost: int = 15):
        self.iou_thresh = iou_thresh
        self.max_lost = max_lost
        self.next_id = 1
        self.tracks = {}

    @staticmethod
    def _iou(a, b) -> float:
        x1 = max(a[0], b[0])
        y1 = max(a[1], b[1])
        x2 = min(a[2], b[2])
        y2 = min(a[3], b[3])
        inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
        area_a = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
        area_b = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
        return inter / (area_a + area_b - inter + 1e-6)

    def update(self, raw_faces):
        predicted = {tid: t["box"] + t["vel"] for tid, t in self.tracks.items()}
        results = []
        used_tids = set()

        for row in raw_faces:
            x, y, w, h = row[0], row[1], row[2], row[3]
            box = np.array([x, y, x + w, y + h], dtype=np.float32)
            best_iou = 0.0
            best_tid = None
            for tid, pred_box in predicted.items():
                if tid in used_tids:
                    continue
                score = self._iou(box, pred_box)
                if score > best_iou:
                    best_iou = score
                    best_tid = tid

            if best_iou >= self.iou_thresh and best_tid is not None:
                prev_box = self.tracks[best_tid]["box"]
                vel = 0.5 * (box - prev_box) + 0.5 * self.tracks[best_tid]["vel"]
                self.tracks[best_tid] = {"box": box, "vel": vel, "lost": 0}
                used_tids.add(best_tid)
                results.append((best_tid, box, row))
            else:
                tid = self.next_id
                self.next_id += 1
                self.tracks[tid] = {
                    "box": box,
                    "vel": np.zeros(4, dtype=np.float32),
                    "lost": 0,
                }
                used_tids.add(tid)
                results.append((tid, box, row))

        for tid in list(self.tracks.keys()):
            if tid not in used_tids:
                self.tracks[tid]["lost"] += 1
                self.tracks[tid]["box"] = self.tracks[tid]["box"] + self.tracks[tid]["vel"]
                if self.tracks[tid]["lost"] > self.max_lost:
                    del self.tracks[tid]

        return results


class FacePipeline:
    def __init__(self, args):
        self.args = args
        self.det_w = args.det_width
        self.det_h = args.det_height
        self.detector = cv2.FaceDetectorYN.create(
            args.yunet_model, "", (max(64, self.det_w or 640), max(64, self.det_h or 360)),
            args.det_score, 0.3, 5000
        )
        self.recognizer = cv2.FaceRecognizerSF.create(args.sface_model, "")
        emb = np.load(args.bob_emb).astype(np.float32).reshape(1, -1)
        norm = np.linalg.norm(emb)
        if norm > 1e-6:
            emb = emb / norm
        self.bob_emb = emb
        self.tracker = FaceTracker(iou_thresh=0.18, max_lost=15)
        self.memory = {}
        self.frame_idx = 0
        self.cur_det_size = (0, 0)

        dummy = np.zeros((max(64, self.det_h or 360), max(64, self.det_w or 640), 3), dtype=np.uint8)
        self.detector.setInputSize((dummy.shape[1], dummy.shape[0]))
        self.cur_det_size = (dummy.shape[1], dummy.shape[0])
        self.detector.detect(dummy)
        self.recognizer.feature(np.zeros((112, 112, 3), dtype=np.uint8))

    def infer(self, yuv_or_bgr: np.ndarray, is_yuv: bool, w: int, h: int):
        dw = self.det_w if self.det_w > 0 else w
        dh = self.det_h if self.det_h > 0 else h

        if is_yuv and (w == dw * 2) and (h == dh * 2):
            y_plane = yuv_or_bgr[:h, :]
            u_plane = yuv_or_bgr[h : h + h // 4, :].reshape((h // 2, w // 2))
            v_plane = yuv_or_bgr[h + h // 4 :, :].reshape((h // 2, w // 2))
            y_half = y_plane[::2, ::2]
            u_half = u_plane[::2, ::2]
            v_half = v_plane[::2, ::2]
            yuv_small = np.vstack([
                y_half,
                u_half.reshape((dh // 4, dw)),
                v_half.reshape((dh // 4, dw)),
            ])
            det_img = cv2.cvtColor(yuv_small, cv2.COLOR_YUV2BGR_I420)
            sx = 2.0
            sy = 2.0
        else:
            bgr_full = cv2.cvtColor(yuv_or_bgr, cv2.COLOR_YUV2BGR_I420) if is_yuv else yuv_or_bgr
            if dw != w or dh != h:
                det_img = cv2.resize(bgr_full, (dw, dh), interpolation=cv2.INTER_LINEAR)
                sx = float(w) / float(dw)
                sy = float(h) / float(dh)
            else:
                det_img = bgr_full
                sx = 1.0
                sy = 1.0

        if self.cur_det_size != (dw, dh):
            self.detector.setInputSize((dw, dh))
            self.cur_det_size = (dw, dh)

        _, faces = self.detector.detect(det_img)
        if faces is None or len(faces) == 0:
            self.tracker.update([])
            self.frame_idx += 1
            return [], 0

        scaled_faces = faces.copy()
        if sx != 1.0 or sy != 1.0:
            scaled_faces[:, 0] *= sx
            scaled_faces[:, 1] *= sy
            scaled_faces[:, 2] *= sx
            scaled_faces[:, 3] *= sy
            scaled_faces[:, 4:14:2] *= sx
            scaled_faces[:, 5:14:2] *= sy

        tracked = self.tracker.update(scaled_faces)

        active_tids = set(self.tracker.tracks.keys())
        for old_tid in list(self.memory.keys()):
            if old_tid not in active_tids:
                del self.memory[old_tid]

        bob_found = 0
        bob_tid = None
        need_verify = []

        for tid, box, row in tracked:
            st = self.memory.get(tid)
            if st is not None and (self.frame_idx - st["last_verified"]) < self.args.reverify_interval:
                if st["is_bob"]:
                    bob_found = 1
                    bob_tid = tid
            else:
                need_verify.append((tid, box, row))

        skipped_verifications = 0
        if bob_found:
            skipped_verifications = len(need_verify)
            for tid, _, _ in need_verify:
                if tid not in self.memory:
                    self.memory[tid] = {
                        "is_bob": False,
                        "score": 0.0,
                        "last_verified": self.frame_idx,
                        "fail_streak": 1,
                    }
        elif need_verify:
            bgr = cv2.cvtColor(yuv_or_bgr, cv2.COLOR_YUV2BGR_I420) if is_yuv else yuv_or_bgr
            need_verify.sort(
                key=lambda item: (
                    1 if self.memory.get(item[0], {}).get("is_bob", False) else 0,
                    self.memory.get(item[0], {}).get("score", -1.0),
                ),
                reverse=True,
            )
            for idx, (tid, _, row) in enumerate(need_verify):
                crop = self.recognizer.alignCrop(bgr, row)
                feat = self.recognizer.feature(crop)
                score = float(self.recognizer.match(self.bob_emb, feat, cv2.FaceRecognizerSF_FR_COSINE))
                matched = score >= self.args.sface_thresh
                st = self.memory.get(tid)
                if matched:
                    self.memory[tid] = {
                        "is_bob": True,
                        "score": score,
                        "last_verified": self.frame_idx,
                        "fail_streak": 0,
                    }
                    bob_found = 1
                    bob_tid = tid
                    rem = need_verify[idx + 1 :]
                    skipped_verifications = len(rem)
                    for rtid, _, _ in rem:
                        if rtid not in self.memory:
                            self.memory[rtid] = {
                                "is_bob": False,
                                "score": 0.0,
                                "last_verified": self.frame_idx,
                                "fail_streak": 1,
                            }
                    break
                else:
                    if st is None:
                        self.memory[tid] = {
                            "is_bob": False,
                            "score": score,
                            "last_verified": self.frame_idx,
                            "fail_streak": 1,
                        }
                    else:
                        st["fail_streak"] += 1
                        st["score"] = score
                        st["last_verified"] = self.frame_idx
                        if st["fail_streak"] >= self.args.bob_lost_tolerance:
                            st["is_bob"] = False

        censor_candidates = []
        for tid, box, _ in tracked:
            if bob_found and tid == bob_tid:
                continue
            st = self.memory.get(tid)
            if st is not None and st["is_bob"]:
                continue
            bw = max(1.0, float(box[2] - box[0]))
            bh = max(1.0, float(box[3] - box[1]))
            px = bw * self.args.pad
            py = bh * self.args.pad
            x1 = max(0, int(box[0] - px))
            y1 = max(0, int(box[1] - py))
            x2 = min(w, int(box[2] + px))
            y2 = min(h, int(box[3] + py))
            cw = max(0, x2 - x1)
            ch = max(0, y2 - y1)
            if cw > 0 and ch > 0:
                censor_candidates.append((cw * ch, BoundingBox(x=x1, y=y1, w=cw, h=ch)))

        censor_candidates.sort(key=lambda t: t[0], reverse=True)
        censor_boxes = [item[1] for item in censor_candidates[:MAX_BOXES]]
        aux_metric = ((bob_found & 0xFFFF) << 16) | (skipped_verifications & 0xFFFF)
        self.frame_idx += 1
        return censor_boxes, aux_metric


def configure_cpu_threads(ort_threads: int):
    val = str(max(1, ort_threads))
    os.environ["OMP_NUM_THREADS"] = val
    os.environ["OPENBLAS_NUM_THREADS"] = val
    os.environ["MKL_NUM_THREADS"] = val
    os.environ["ORT_NUM_THREADS"] = val
    cv2.setNumThreads(max(1, ort_threads))
    cv2.ocl.setUseOpenCL(False)


def connect_broker_pipe(timeout_sec: float = 10.0):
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


def extract_slot_frame(arena: ShmArena, slot_idx: int):
    if slot_idx >= NUM_SLOTS:
        return None, 0, 0, 0, 0, 0
    slot = arena.slots[slot_idx]
    pix_fmt = int(slot.pix_fmt)
    w = int(slot.width)
    h = int(slot.height)
    vlen = int(slot.video_len)
    b0 = int(slot.video_data[0])
    b1 = int(slot.video_data[1])
    b16 = int(slot.video_data[16])

    if pix_fmt == PIX_FMT_YUV420P and w > 0 and h > 0:
        expected = (w * h * 3) // 2
        if expected <= vlen <= SLOT_VIDEO_SIZE:
            raw_view = np.ctypeslib.as_array(slot.video_data, shape=(SLOT_VIDEO_SIZE,))
            yuv = raw_view[:expected].reshape((h * 3 // 2, w)).copy()
            del raw_view
            return yuv, True, pix_fmt, w, h, b0, b1
    return None, False, pix_fmt, w, h, b0, b16


def infer_face_sim(b0: int, b1: int, w: int, h: int, args):
    det_delay = max(0.0, (args.det_ms + random.uniform(-args.det_jitter_ms, args.det_jitter_ms)) / 1000.0)
    time.sleep(det_delay)
    num_faces = b1 % 5
    if num_faces == 0:
        return [], 0
    w = max(320, w)
    h = max(240, h)
    detected_boxes = [
        BoundingBox(x=min(w - 60, 32 + i * 64), y=min(h - 60, 40), w=56, h=56)
        for i in range(num_faces)
    ]
    bob_present = (b0 % 3 != 0)
    bob_index = (b0 % num_faces) if bob_present else -1
    censor_boxes = []
    bob_found = 0
    skipped = 0
    for idx, box in enumerate(detected_boxes):
        ver_delay = max(0.0, (args.verify_ms + random.uniform(-args.verify_jitter_ms, args.verify_jitter_ms)) / 1000.0)
        time.sleep(ver_delay)
        if idx == bob_index:
            bob_found = 1
            rem = detected_boxes[idx + 1 :]
            skipped = len(rem)
            censor_boxes.extend(rem)
            break
        censor_boxes.append(box)
    aux_metric = ((bob_found & 0xFFFF) << 16) | (skipped & 0xFFFF)
    return censor_boxes, aux_metric


def infer_rapidocr_sim(b16: int, args):
    delay = max(0.0, (args.ocr_ms + random.uniform(-args.ocr_jitter_ms, args.ocr_jitter_ms)) / 1000.0)
    time.sleep(delay)
    boxes = []
    if b16 % 2 == 1:
        boxes.append(BoundingBox(x=24, y=220, w=110, h=26))
    if b16 % 3 == 0:
        boxes.append(BoundingBox(x=16, y=140, w=180, h=36))
    return boxes, 0


def process_single_frame(arena: ShmArena, msg: ControlMsg, args, face_pipe):
    frame, is_yuv, pix_fmt, w, h, b0, b1_or_b16 = extract_slot_frame(arena, msg.slot_idx)
    if args.role == "face":
        if face_pipe is not None and frame is not None:
            return face_pipe.infer(frame, is_yuv, w, h)
        return infer_face_sim(b0, b1_or_b16, w, h, args)
    return infer_rapidocr_sim(b1_or_b16, args)


def safe_cleanup(pipe, arena_ref, mm):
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
    parser.add_argument("--role", required=True, choices=["face", "ocr"])
    parser.add_argument("--det-ms", type=float, default=10.0)
    parser.add_argument("--det-jitter-ms", type=float, default=3.0)
    parser.add_argument("--verify-ms", type=float, default=9.0)
    parser.add_argument("--verify-jitter-ms", type=float, default=3.0)
    parser.add_argument("--ocr-ms", type=float, default=28.0)
    parser.add_argument("--ocr-jitter-ms", type=float, default=10.0)
    parser.add_argument("--ort-threads", type=int, default=2)
    parser.add_argument("--yunet-model", default=r"data\tests\models\face_detection_yunet_2023mar.onnx")
    parser.add_argument("--sface-model", default=r"data\tests\models\face_recognition_sface_2021dec.onnx")
    parser.add_argument("--bob-emb", default=r"data\tests\bob_embedding.npy")
    parser.add_argument("--det-width", type=int, default=640)
    parser.add_argument("--det-height", type=int, default=360)
    parser.add_argument("--det-score", type=float, default=0.55)
    parser.add_argument("--sface-thresh", type=float, default=0.363)
    parser.add_argument("--reverify-interval", type=int, default=15)
    parser.add_argument("--bob-lost-tolerance", type=int, default=2)
    parser.add_argument("--pad", type=float, default=0.20)
    parser.add_argument("--sim", action="store_true")
    args = parser.parse_args()

    configure_cpu_threads(args.ort_threads)

    face_pipe = None
    if args.role == "face" and not args.sim:
        if os.path.exists(args.yunet_model) and os.path.exists(args.sface_model) and os.path.exists(args.bob_emb):
            face_pipe = FacePipeline(args)

    role_map = {
        "face": ROLE_FACE_AI,
        "ocr": ROLE_OCR_AI,
    }
    role_id = role_map[args.role]

    mm = None
    arena_ref = []
    pipe = INVALID_HANDLE_VALUE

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

        while True:
            msg = pipe_read_msg(pipe)
            if msg is None:
                break
            if msg.type == MSG_SHUTDOWN:
                break
            if msg.type != MSG_PROCESS_FRAME:
                continue

            t0 = time.perf_counter_ns()
            boxes, aux_metric = process_single_frame(arena_ref[0], msg, args, face_pipe)
            proc_us = min(0xFFFFFFFF, (time.perf_counter_ns() - t0) // 1000)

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
            out.aux_metric = aux_metric
            out.proc_us = proc_us

            if not pipe_write_msg(pipe, out):
                break
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        print(f"[AI_WORKER {args.role}] error: {exc}", file=sys.stderr)
        return 1
    finally:
        safe_cleanup(pipe, arena_ref, mm)

    return 0


if __name__ == "__main__":
    sys.exit(main())
