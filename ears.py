"""듣기: 소리 → 말 단위 → 글. 앱(app.py)과 음성 총무 스킬(voice_feed.py)이 같이 쓴다."""
import logging
import queue
import threading

from audio import Capture
from brain import read_words, spell_names
from stt import Transcriber

log = logging.getLogger("sidekick")

WHO = {"me": "나", "others": "상대"}


class Ears:
    def __init__(self, on_text, deaf, saved, allowed=tuple(WHO)):
        """on_text(화자, 글, 앞줄을 대신하는지, 말이 끝난 시각)은 받아쓰기 스레드에서 부른다. deaf()가 참인 동안 들은 말은 버린다."""
        self.on_text, self.deaf = on_text, deaf
        self.speech = queue.Queue()
        self.stt = None
        self.captures = {
            s: Capture(s, self._heard, saved.get(s, {}).get("device"), s in allowed and saved.get(s, {}).get("enabled", True))
            for s in WHO
        }

    def load(self):
        """음성 인식 모델을 올린다. 오래 걸리므로 부르는 쪽이 스레드를 고른다."""
        self.stt = Transcriber()

    def start(self, listen=True):
        threading.Thread(target=self._write, daemon=True, name="stt-worker").start()
        if listen:
            for capture in self.captures.values():
                capture.start()

    def _heard(self, source, audio, ended):
        # 헤드셋 없이 스피커로 들으면 상대 말이 마이크로도 들어와 내 말로 한 번 더 적힌다
        if not self.deaf() and not (source == "me" and self.captures["others"].played(audio, ended)):
            self.speech.put((source, audio, ended))

    def _write(self):
        while True:
            source, audio, ended = self.speech.get()
            try:
                text, again = self.stt.listen(source, audio, ended)
            except Exception:
                log.exception("음성 인식 실패")
                continue
            if text:
                self.on_text(source, spell_names(text, read_words()), again, ended)
