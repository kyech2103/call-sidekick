"""듣기(말 자르기 → 받아쓰기)의 결과와 속도를 재어 둔다. 듣는 코드를 바꾸기 전과 뒤를 비교할 때 쓴다.
사용법: baseline.py 결과.json [횟수]      재기
        baseline.py --compare 전.json 후.json   비교 (글이나 자른 곳이 다르거나, 느려졌거나, 메모리가 늘었으면 실패)
tests/wav의 1~5.wav를 쓴다. 재는 동안 다른 무거운 프로그램은 끈다."""
import ctypes, json, statistics, sys, time, wave
from pathlib import Path
sys.path.insert(0, ".")
SLACK = 1.15  # 같은 코드를 다시 재도 이만큼은 흔들린다


def memory_mb():
    size = (ctypes.c_size_t * 10)()  # PROCESS_MEMORY_COUNTERS. [2]가 지금 쓰는 메모리(WorkingSetSize)
    k = ctypes.WinDLL("kernel32"); k.GetCurrentProcess.restype = ctypes.c_void_p
    k.K32GetProcessMemoryInfo(ctypes.c_void_p(k.GetCurrentProcess()), size, ctypes.sizeof(size))
    return round(size[2] / 2**20)


def measure(times):
    began = time.perf_counter()
    import numpy as np
    from audio import BLOCK, RATE, Segmenter
    from stt import Transcriber
    imported = time.perf_counter(); stt = Transcriber(); loaded = time.perf_counter()

    def clip(n):
        with wave.open(f"tests/wav/{n}.wav") as w: return np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
    still = lambda sec: np.zeros(int(sec * RATE), np.float32)
    # 1.2초 쉬면 앞말과 합쳐 다시 듣고, 3초 쉬면 따로 듣는다. 두 경우를 다 지나가게 한다
    sound = np.concatenate([still(1), clip(1), still(1.2), clip(2), still(3), clip(3), still(1.2), clip(4), still(3), clip(5), still(1)])
    runs = []
    for _ in range(times):
        seg, pieces, vad = Segmenter(), [], []
        stt.last.clear(); cpu, t0 = time.process_time(), time.perf_counter()
        for i in range(0, len(sound) - BLOCK, BLOCK):
            t = time.perf_counter(); audio = seg.feed(sound[i:i + BLOCK]); vad.append(time.perf_counter() - t)
            if audio is None: continue
            end = i + BLOCK - round(seg.length * RATE); t = time.perf_counter(); text, again = stt.listen("others", audio, end / RATE)
            pieces.append({"start": round((end - len(audio)) / RATE, 3), "end": round(end / RATE, 3), "text": text, "again": again, "sec": time.perf_counter() - t})
        runs.append({"pieces": pieces, "vad_ms": statistics.mean(vad) * 1000, "cpu": time.process_time() - cpu, "wall": time.perf_counter() - t0})
    what = lambda r: [(p["start"], p["end"], p["text"], p["again"]) for p in r["pieces"]]
    assert all(what(r) == what(runs[0]) for r in runs), "같은 소리인데 돌릴 때마다 결과가 다르다"
    wait = [statistics.median(r["pieces"][i]["sec"] for r in runs) for i in range(len(runs[0]["pieces"]))]
    mid = lambda key: round(statistics.median(r[key] for r in runs), 2)
    return {"sound_sec": round(len(sound) / RATE, 1), "gpu": stt.on_gpu, "import_sec": round(imported - began, 2), "load_sec": round(loaded - imported, 2),
            "vad_ms": mid("vad_ms"), "stt_median": round(statistics.median(wait), 2), "stt_worst": round(max(wait), 2), "cpu_sec": mid("cpu"), "wall_sec": mid("wall"),
            "memory_mb": memory_mb(), "pieces": [{k: v for k, v in p.items() if k != "sec"} | {"stt_sec": round(w, 2)} for p, w in zip(runs[0]["pieces"], wait)]}


def compare(old, new):
    bad = []
    same = lambda d: [{k: v for k, v in p.items() if k != "stt_sec"} for p in d["pieces"]]
    if same(old) != same(new):
        bad.append("글이나 자른 곳이 다름")
        for a, b in zip(same(old), same(new)):
            if a != b: print("  전", a, "\n  후", b)
    for key in ("import_sec", "load_sec", "vad_ms", "stt_median", "stt_worst", "cpu_sec", "memory_mb"):
        worse = new[key] > old[key] * SLACK
        print(f"{'✕' if worse else ' '} {key:11} {old[key]:>8} → {new[key]}")
        if worse: bad.append(key)
    sys.exit("나빠진 것: " + ", ".join(bad) if bad else print("손실 없음"))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    if sys.argv[1] == "--compare":
        compare(*(json.loads(Path(p).read_text("utf-8")) for p in sys.argv[2:4]))
    else:
        found = measure(int(sys.argv[2]) if len(sys.argv) > 2 else 3)
        Path(sys.argv[1]).write_text(json.dumps(found, ensure_ascii=False, indent=1), "utf-8")
        for p in found["pieces"]: print(f"{p['start']:6.2f}~{p['end']:6.2f} {'다시' if p['again'] else '    '} {p['stt_sec']:5.2f}초 {p['text']}")
        print({k: v for k, v in found.items() if k != "pieces"})
