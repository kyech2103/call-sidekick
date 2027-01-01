"""소리 캡처 + 발화 단위로 자르기.

- others: 스피커로 나가는 소리(통화 상대방 음성)를 WASAPI loopback으로 캡처
- me: 내 마이크

끊는 기준은 RealtimeSTT(무음 0.6초, 최소 0.5초)와 meetily(Silero 0.50/0.35,
앞쪽 여유 0.3초, 최소 발화 0.25초)의 값을 따른다.
"""
import threading
import time
import warnings
from collections import deque
from pathlib import Path

import numpy as np
import onnxruntime
import soundcard as sc

RATE = 16000
FRAME = 512  # Silero가 요구하는 프레임 크기 (32ms)
BLOCK = FRAME * 4  # 128ms씩 읽는다
FRAME_SEC = FRAME / RATE

warnings.filterwarnings("ignore", category=sc.SoundcardRuntimeWarning)


class Voice:
    """소리를 프레임마다 말소리일 확률로 바꾼다 (Silero VAD v6). faster-whisper 1.2.1이 부르던 방식 그대로다."""

    CONTEXT = 64  # 앞 프레임의 끝을 이만큼 붙여서 본다

    def __init__(self):
        options = onnxruntime.SessionOptions()
        options.inter_op_num_threads = options.intra_op_num_threads = 1
        options.enable_cpu_mem_arena = False
        options.log_severity_level = 4
        path = Path(__file__).with_name("models") / "silero_vad_v6.onnx"
        self.session = onnxruntime.InferenceSession(path, options, providers=["CPUExecutionProvider"])

    def __call__(self, audio):
        """audio의 마지막 CONTEXT개를 0으로 바꾼다. 원래부터 이랬고, 없애면 말을 자르는 곳이 조금 달라지므로 그대로 둔다."""
        frames = audio.reshape(-1, FRAME)
        frames[-1, -self.CONTEXT:] = 0
        before = np.roll(frames[:, -self.CONTEXT:], 1, 0)
        state = np.zeros((1, 1, 128), np.float32)
        return self.session.run(None, {"input": np.concatenate([before, frames], 1), "h": state, "c": state})[0]


def quiet_spot(audio):
    """쉬지 않는 말을 끊을 자리. 낱말 가운데를 자르면 "초딩처럼"이 "코딩처럼"이 되므로 마지막 2초에서 가장 조용한 틈을 고른다."""
    tail = audio[-62 * FRAME:]
    power = np.convolve(np.mean(tail.reshape(-1, FRAME) ** 2, axis=1), np.ones(6), "valid")
    return len(audio) - len(tail) + (int(np.argmin(power)) + 3) * FRAME


def echoes(audio, played):
    """마이크에 들어온 audio가 스피커에서 난 played의 메아리인가. played는 앞으로 20틀, 뒤로 4틀 길다(마이크에는 늦게 들어온다).
    소리 크기의 오르내림을 견준다. 0.8이면 보통 방의 메아리 95%를 거르고, 둘이 동시에 계속 말해도 내 말은 3%쯤만 잃는다.
    shortcut: 많이 울리는 방은 65%만 거른다. 더 필요하면 진짜 메아리 제거(AEC)를 쓴다."""
    def shape(a):
        return np.mean(a[: len(a) // FRAME * FRAME].reshape(-1, FRAME) ** 2, axis=1) ** 0.25

    mine, theirs, best = shape(audio), shape(played), 0.0
    mine = mine - mine.mean()
    for i in range(len(theirs) - len(mine) + 1):
        part = theirs[i : i + len(mine)] - theirs[i : i + len(mine)].mean()
        size = float(np.sqrt((mine**2).sum() * (part**2).sum()))
        best = max(best, float((mine * part).sum()) / size if size > 1e-9 else 0.0)
    return best > 0.8


class Segmenter:
    """오디오 블록을 받아 완성된 발화(np.float32)를 돌려준다."""

    START, STOP = 0.50, 0.35
    SILENCE = 0.6
    MIN_SPEECH = 0.25
    PRE_ROLL = 0.5
    # 여럿이 쉬지 않고 떠들면 0.6초 틈이 거의 없다. 3초가 넘으면 숨 쉬는 틈에서도 끊어 화면이 따라가게 한다.
    # 짧게 끊어 틀리게 들은 말은 stt.py가 앞말과 합쳐 다시 듣고 바로잡는다
    LONG, SHORT_SILENCE = 3.0, 0.2
    MAX_LEN = 6.0

    def __init__(self):
        self.vad = Voice()
        self.history = np.zeros(RATE, np.float32)  # VAD 워밍업용 직전 1초
        self.pre = np.zeros(0, np.float32)
        self._reset()

    def _reset(self):
        self.active = False
        self.chunks = []
        self.length = self.speech = self.silence = 0.0

    def _probs(self, block):
        window = np.concatenate([self.history, block])
        window = window[len(window) % FRAME:]
        self.history = window[-RATE:]
        return np.asarray(self.vad(window)).reshape(-1)[-(len(block) // FRAME):]

    def feed(self, block):
        for p in self._probs(block):
            if p >= self.START or (self.active and p >= self.STOP):
                self.speech += FRAME_SEC
                self.silence = 0.0
                if not self.active:
                    self.active = True
                    self.chunks = [self.pre]
            elif self.active:
                self.silence += FRAME_SEC
        if not self.active:
            self.speech = 0.0
            self.pre = np.concatenate([self.pre, block])[-int(self.PRE_ROLL * RATE):]
            return None
        self.chunks.append(block)
        self.length += len(block) / RATE
        enough = self.SILENCE if self.length < self.LONG else self.SHORT_SILENCE
        if self.silence < enough and self.length < self.MAX_LEN:
            return None
        audio = np.concatenate(self.chunks)
        long_enough = self.speech >= self.MIN_SPEECH
        cut = len(audio) if self.silence >= enough else quiet_spot(audio)
        audio, rest = audio[:cut], audio[cut:]
        self.pre = np.zeros(0, np.float32)
        self._reset()
        if len(rest):  # 아직 말하는 중이다. 남은 소리부터 이어 듣는다
            self.active, self.chunks = True, [rest]
            self.length = self.speech = len(rest) / RATE
        return audio if long_enough else None


class Louder:
    """윈도우 볼륨을 낮추면 상대방 음성도 작게 들어온다. 최근에 가장 컸던 소리를 기준으로 키워 준다."""

    def __init__(self):
        self.peak = 0.0

    def __call__(self, block):
        now = float(np.abs(block).max())
        if now > 1e-4:  # 아무 소리도 없는 동안에는 기준을 바꾸지 않는다
            self.peak = max(now, self.peak * 0.998)  # 약 45초에 반으로
        return block * min(60.0, max(1.0, 0.4 / self.peak)) if self.peak else block


def list_devices():
    return {
        "others": [{"id": s.id, "name": s.name} for s in sc.all_speakers()],
        "me": [{"id": m.id, "name": m.name} for m in sc.all_microphones()],
    }


class Capture(threading.Thread):
    """기기 하나를 계속 녹음한다. 기본 기기가 바뀌거나 뽑히면 알아서 다시 연다."""

    def __init__(self, source, on_speech, device_id=None, enabled=True):
        super().__init__(daemon=True, name=f"capture-{source}")
        self.source, self.on_speech = source, on_speech
        self.device_id, self.enabled = device_id, enabled
        self.level = 0.0
        self.error = None
        self.device_name = None
        self.recent, self.at = deque(maxlen=12 * RATE // BLOCK), 0.0  # 방금 들은 소리와 그 끝 시각

    def played(self, audio, ended):
        """ended에 끝난 마이크 소리 audio가 이 기기에서 난 소리의 메아리인가."""
        sound = np.concatenate([np.zeros(0, np.float32), *list(self.recent)])
        stop = len(sound) - round((self.at - ended) * RATE) + 4 * FRAME
        start = stop - len(audio) - 24 * FRAME
        if stop <= 0 or start >= len(sound):
            return False
        return echoes(audio, np.pad(sound[max(start, 0) : stop], (max(-start, 0), max(stop - len(sound), 0))))

    def _device(self):
        if self.source == "me":
            return sc.get_microphone(self.device_id) if self.device_id else sc.default_microphone()
        speaker = sc.get_speaker(self.device_id) if self.device_id else sc.default_speaker()
        return sc.get_microphone(speaker.id, include_loopback=True)

    def run(self):
        while True:
            if not self.enabled:
                self.level, self.error = 0.0, None
                time.sleep(0.3)
                continue
            try:
                self._record()
                self.error = None
            except Exception as e:  # 기기 분리, 절전 복귀 등
                self.error, self.level = f"{type(e).__name__}: {e}", 0.0
                time.sleep(2)

    def _record(self):
        device = self._device()
        self.device_name = device.name
        segmenter = Segmenter()
        louder = Louder() if self.source == "others" else lambda block: block  # 마이크는 그대로. 키우면 방 안의 다른 소리까지 들린다
        checked = time.monotonic()
        with device.recorder(samplerate=RATE, channels=1, blocksize=BLOCK) as rec:
            self.error = None
            while self.enabled:
                block = rec.record(numframes=BLOCK)[:, 0].astype(np.float32)
                self.recent.append(block)
                self.at = time.monotonic()
                self.level = float(np.sqrt(np.mean(block**2)))
                audio = segmenter.feed(louder(block))
                if audio is not None:
                    self.on_speech(self.source, audio, time.monotonic() - segmenter.length)  # 다음 토막으로 넘긴 소리는 뺀 시각
                if time.monotonic() - checked > 3:
                    checked = time.monotonic()
                    if self._device().id != device.id:
                        return
