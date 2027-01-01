"""듣기 연결부를 가짜 소리와 가짜 받아쓰기로 확인한다. 마이크와 모델을 쓰지 않는다."""
import logging, queue, sys; sys.path.insert(0, ".")
import ears

class Mic:
    def __init__(self, source, on_speech, device_id=None, enabled=True): self.source, self.on_speech, self.device_id, self.enabled, self.started = source, on_speech, device_id, enabled, False
    def start(self): self.started = True
    def played(self, audio, ended): return audio == "메아리"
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
hear = lambda who, audio: e.captures["me"].on_speech(who, audio, 0.0)
hear("me", "안녕"); assert got.get(timeout=2) == ("me", "안녕", False)
hear("me", "고장"); hear("others", "이어서"); assert got.get(timeout=2) == ("others", "이어서", True)  # 한 번 실패해도 계속 듣는다
hear("me", ""); deaf[0] = True; hear("me", "멈춘 동안"); deaf[0] = False; hear("me", "다시"); assert got.get(timeout=2) == ("me", "다시", False)
hear("me", "정척이 시험"); assert got.get(timeout=2) == ("me", "정처기 시험", False)  # 받아쓴 글은 단어장을 거쳐 나간다
hear("me", "메아리"); hear("others", "메아리"); assert got.get(timeout=2) == ("others", "메아리", True)  # 스피커에서 마이크로 되돌아온 말만 버린다
# 쉬지 않는 말은 6초에서 끊되, 낱말 가운데가 아니라 마지막 2초의 조용한 틈에서 끊고 나머지는 다음 토막으로 넘긴다
import numpy as np; from audio import BLOCK, RATE, Segmenter
voice = np.sin(np.arange(RATE * 9) * 0.1).astype(np.float32); voice[int(4.9 * RATE):int(5.1 * RATE)] *= 0.01
seg = Segmenter(); seg._probs = lambda block: [0.9 if block.any() else 0.0] * 4; out, ends = [], []
sound = np.concatenate([voice, np.zeros(RATE, np.float32)])
for i in range(0, len(sound) - BLOCK, BLOCK):
    if (piece := seg.feed(sound[i:i + BLOCK])) is not None: out.append(piece); ends.append(i + BLOCK - round(seg.length * RATE))
assert abs(len(out[0]) / RATE - 5.0) < 0.1, len(out[0]) / RATE
joined = np.concatenate(out); assert np.array_equal(joined, sound[:len(joined)]) and len(joined) >= len(voice)  # 빠지거나 겹치는 소리가 없다
assert ends[0] == len(out[0]) and ends[1] == len(joined)  # 끝난 시각은 넘긴 소리를 뺀 것이다
# 스피커에서 난 소리가 작고 늦게 마이크로 들어오면 메아리다. 동시에 난 다른 소리, 아무것도 틀지 않은 때는 아니다
from audio import Capture
rng = np.random.default_rng(0)
talk = lambda: (rng.normal(0, 1, (62, BLOCK)) * rng.uniform(0, 1, (62, 1)) ** 2).astype(np.float32).ravel()  # 음절마다(128ms) 크기가 바뀌는 8초
theirs, mine = talk(), talk(); speaker = Capture("others", None); echo = lambda t: theirs[int((t - 3 - 0.3) * RATE):int((t - 0.3) * RATE)] * 0.05
assert not speaker.played(echo(7.0), 107.0)
speaker.recent.extend(theirs[: 7 * RATE // BLOCK * BLOCK].reshape(-1, BLOCK)); speaker.at = 100 + len(speaker.recent) * BLOCK / RATE
assert speaker.played(echo(6.5), 106.5) and speaker.played(echo(5.0), 105.0) and not speaker.played(mine[: 3 * RATE], 106.5)
assert not speaker.played(echo(6.5), 300.0) and not speaker.played(echo(6.5), 50.0)  # 시각이 맞지 않으면 견주지 않는다
print("듣기 연결부 시험 통과")
