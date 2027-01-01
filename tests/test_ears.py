"""듣기 연결부를 가짜 소리와 가짜 받아쓰기로 확인한다. 마이크와 모델을 쓰지 않는다."""
import logging, queue, sys; sys.path.insert(0, ".")
import ears

class Mic:
    def __init__(self, source, on_speech, device_id=None, enabled=True): self.source, self.on_speech, self.device_id, self.enabled, self.started = source, on_speech, device_id, enabled, False
    def start(self): self.started = True
class Writer:
    def listen(self, source, audio, ended):
        if audio == "고장": raise RuntimeError("받아쓰기 실패")
        return audio, source == "others"
ears.Capture, ears.Transcriber = Mic, Writer
logging.disable(logging.CRITICAL)

got, deaf = queue.Queue(), [False]
e = ears.Ears(lambda *x: got.put(x[:3]), lambda: deaf[0], {"me": {"device": "d1"}, "others": {"enabled": False}})
assert (e.captures["me"].device_id, e.captures["me"].enabled, e.captures["others"].enabled) == ("d1", True, False)  # 저장해 둔 설정을 따른다
assert not ears.Ears(None, None, {}, ["others"]).captures["me"].enabled  # 허락하지 않은 소리는 설정과 상관없이 듣지 않는다
e.load(); e.start(listen=False); assert not e.captures["me"].started
e.start(); assert all(c.started for c in e.captures.values())
hear = e.captures["me"].on_speech
hear("me", "안녕"); assert got.get(timeout=2) == ("me", "안녕", False)
hear("me", "고장"); hear("others", "이어서"); assert got.get(timeout=2) == ("others", "이어서", True)  # 한 번 실패해도 계속 듣는다
hear("me", ""); deaf[0] = True; hear("me", "멈춘 동안"); deaf[0] = False; hear("me", "다시"); assert got.get(timeout=2) == ("me", "다시", False)
print("듣기 연결부 시험 통과")
