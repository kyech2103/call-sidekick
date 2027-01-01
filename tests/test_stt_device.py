"""받아쓰기를 어느 장치로 할지 고르는 규칙을 가짜 장치로 확인한다. 모델을 쓰지 않는다."""
import contextlib, io, os, sys; sys.path.insert(0, ".")
from types import SimpleNamespace as Device
import stt

ERROR = stt.transcribe_cpp.errors.TranscribeError
stt.download = lambda cpu=False: "작은 것" if cpu else "큰 것"

def choose(speeds, broken=(), room=8e9):
    """speeds: 장치 종류 -> 2초 음성을 처리하는 시간. 고른 (장치, 모델)을 돌려준다."""
    stt.transcribe_cpp.backends = lambda: [Device(device_type=k, memory_total=room) for k in speeds]
    class T(stt.Transcriber):
        def _load(self, path, device):
            if device.device_type in broken: raise ERROR("고장")
            self.model, self.session = path, device.device_type
        def _pace(self): return speeds[self.session]
    with contextlib.redirect_stdout(io.StringIO()): t = T()
    assert t.on_gpu == (t.session != "cpu") and t.together == (stt.TOGETHER if t.session == "gpu" else 10), vars(t)
    return t.session, t.model

os.environ.pop("CALL_SIDEKICK_STT_CPU", None)
assert choose({"cpu": 1.0, "igpu": 0.4}) == ("igpu", "작은 것")
assert choose({"cpu": 1.0, "igpu": 0.9}) == ("cpu", "작은 것")  # 비슷하면 CPU에 남는다
assert choose({"cpu": 1.0, "igpu": 3.0}) == ("cpu", "작은 것")
assert choose({"cpu": 1.0}) == ("cpu", "작은 것")
assert choose({"cpu": 1.0, "igpu": 0.4}, broken=["igpu"]) == ("cpu", "작은 것")  # 내장 그래픽이 안 되면 CPU로 계속한다
assert choose({"cpu": 1.0, "igpu": 0.4}, room=2e9) == ("cpu", "작은 것")
assert choose({"cpu": 1.0, "igpu": 0.1, "gpu": 0.2}) == ("gpu", "큰 것")  # 그래픽카드가 있으면 재지 않고 그것을 쓴다
assert choose({"cpu": 1.0, "igpu": 0.4, "gpu": 0.2}, broken=["gpu"]) == ("igpu", "작은 것")
os.environ["CALL_SIDEKICK_STT_CPU"] = "1"
assert choose({"cpu": 1.0, "igpu": 0.1, "gpu": 0.1}) == ("cpu", "작은 것")
print("받아쓰기 장치 고르기 시험 통과")
