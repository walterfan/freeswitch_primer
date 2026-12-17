"""Exercise the call with simulated FreeSWITCH frames and a stub model response."""

import asyncio
from datetime import date, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import wave

from tutor import (
    Lesson, NO_ANSWER, QUIZ_SECONDS, Quiz, RECORD_SECONDS, Tutor,
    find_lesson, read_pcm, serve,
)


CHANNEL = "9a87b5e1-1234-4e73-8644-76d9c285ea19"
QUIZ = Quiz(
    question="小测验：它解决的是事先加固，还是发现已经发生的提权？",
    keywords=("发现",),
    hint="再想想：加固是让坏事更难发生，这一节讲的是哪一半？",
    reveal="它解决的是发现已经发生的提权，靠运行时的监控和日志。",
)
LESSON = Lesson(
    "sec101-2.3", "讲义第二章第三节", ("监控",),
    "把权限变化和异常日志接入监控，能在提权发生后尽快发现。", QUIZ,
)


class StubTutor(Tutor):
    def __init__(self, *, question="什么是提权监控", quiz_answers=()):
        self.lessons = [LESSON]
        self.said = []
        self.tts = SimpleNamespace(generate=self.generate)
        self._question = question
        self._quiz_answers = list(quiz_answers)
        self._asked = False

    def transcribe(self, recording):
        self.rate, self.samples = read_pcm(recording)
        if not self._asked:
            self._asked = True
            return self._question
        return self._quiz_answers.pop(0) if self._quiz_answers else ""

    def generate(self, text, **kwargs):
        self.said.append(text)
        return SimpleNamespace(samples=[0.0] * 1600, sample_rate=16000)


class Switch:
    def __init__(self, reader, *, hangup=False, caller_id=""):
        self.reader = reader
        self.hangup = hangup
        self.caller_id = caller_id
        self.operations = []
        self.closed = False

    def event(self, **headers):
        payload = "\n".join(f"{key}: {value}" for key, value in headers.items()).encode() + b"\n\n"
        self.reader.feed_data(f"Content-Type: text/event-plain\nContent-Length: {len(payload)}\n\n".encode() + payload)

    def write(self, frame):
        command, *headers = frame.decode().strip().splitlines()
        if command == "connect":
            caller_header = f"Caller-Caller-ID-Number: {self.caller_id}\n" if self.caller_id else ""
            self.reader.feed_data((
                "Content-Type: command/reply\nReply-Text: +OK%0A\nControl: single-channel\n"
                f"Socket-Mode: static\nCaller-Destination-Number: 7700\n{caller_header}Unique-ID: {CHANNEL}\n\n"
            ).encode())
            return
        if command == "sendmsg":
            fields = dict(header.split(": ", 1) for header in headers)
            app, argument = fields["execute-app-name"], fields["execute-app-arg"]
            self.operations.append((app, argument))
            if app == "record":
                if self.hangup:
                    self.event(**{"Event-Name": "CHANNEL_HANGUP", "Unique-ID": CHANNEL})
                    return
                media_path, seconds = argument.split()
                assert seconds in {str(RECORD_SECONDS), str(QUIZ_SECONDS)}
                with wave.open(media_path, "wb") as wav:
                    wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                    wav.writeframes(b"\x01\x00" * 4000)
            if app == "playback":
                assert read_pcm(Path(argument))[0] == 16000
            done = {
                "Event-Name": "CHANNEL_EXECUTE_COMPLETE", "Unique-ID": CHANNEL,
                "Application": app, "Application-Response": "FILE%20PLAYED",
            }
            self.event(**done, **{"Application-UUID": "unrelated-operation"})
            self.event(**done, **{"Application-UUID": fields["event-uuid"]})
        self.reader.feed_data(b"Content-Type: command/reply\nReply-Text: +OK\n\n")

    async def drain(self):
        pass

    def close(self):
        self.closed = True

    async def wait_closed(self):
        pass


class DemoTest(unittest.IsolatedAsyncioTestCase):
    async def run_demo(self, *, hangup=False, caller_id="", question="什么是提权监控",
                        quiz_answers=(), seed_state=None):
        reader = asyncio.StreamReader()
        switch = Switch(reader, hangup=hangup, caller_id=caller_id)
        teacher = StubTutor(question=question, quiz_answers=quiz_answers)

        async def fake_listen(handle, host, port, **kwargs):
            self.assertEqual((host, port), ("127.0.0.1", 9070))
            await handle(reader, switch)
            return FakeServer()

        with TemporaryDirectory() as directory, patch("tutor.asyncio.start_server", fake_listen):
            root = Path(directory)
            state_path = root / "review_state.json"
            if seed_state is not None:
                state_path.write_text(json.dumps(seed_state), encoding="utf-8")
            await serve(teacher, root)
            names = {p.name for p in root.iterdir()}
            # welcome/unavailable are pre-synthesized once; review_state.json only appears
            # once a quiz has run. Either way, no per-call "call-*" directory may survive.
            self.assertTrue({"welcome.wav", "unavailable.wav"} <= names)
            self.assertTrue(names <= {"welcome.wav", "unavailable.wav", "review_state.json"})
            self.assertTrue(switch.closed)
            state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}
        return teacher, switch.operations, state

    @staticmethod
    def stub_ollama(connect, spoken_text):
        http = connect.return_value
        response = http.getresponse.return_value.__enter__.return_value
        response.status = 200
        response.read.return_value = json.dumps({
            "done": True, "done_reason": "stop",
            "message": {"content": json.dumps({"spoken_text": spoken_text})},
        }).encode()

    async def test_record_lookup_answer_playback_and_cleanup(self):
        with patch("tutor.HTTPConnection") as connect:
            self.stub_ollama(connect, LESSON.text + "补充说明。" * 30)
            teacher, operations, _ = await self.run_demo(quiz_answers=["看它能不能发现已经发生的事"])
            method, path, payload, _ = connect.return_value.request.call_args.args
            self.assertEqual((method, path), ("POST", "/api/chat"))
            messages = json.loads(payload)["messages"]
            self.assertEqual(json.loads(messages[1]["content"])["lesson"], LESSON.text)
        self.assertEqual(
            [app for app, _ in operations],
            ["playback", "set", "record", "set", "playback", "playback", "set", "record", "set", "playback"],
        )
        self.assertEqual(teacher.rate, 8000)
        self.assertEqual(len(teacher.samples), 4000)
        self.assertEqual(teacher.said[2], f"根据{LESSON.label}。{LESSON.text}")

    async def test_hangup_during_recording_skips_model_and_playback(self):
        with patch("tutor.HTTPConnection") as connect:
            _, operations, _ = await self.run_demo(hangup=True)
            connect.assert_not_called()
        self.assertEqual([app for app, _ in operations], ["playback", "set", "record"])

    async def test_miss_never_calls_model(self):
        with patch.object(StubTutor, "transcribe", return_value="今天会下雨吗"), patch("tutor.HTTPConnection") as connect:
            teacher, _, _ = await self.run_demo()
            connect.assert_not_called()
        self.assertEqual(teacher.said[-1], NO_ANSWER)
        other = Lesson("other", "节", ("suid",), "正文", None)
        self.assertEqual(find_lesson("那 ＳＵＩＤ 呢", [other]), other)

    # --- cognitive-design behavior: retrieval practice, scaffolded hints, spaced review ---

    async def test_quiz_follows_a_correct_answer_and_promotes_the_review_box(self):
        with patch("tutor.HTTPConnection") as connect:
            self.stub_ollama(connect, LESSON.text)
            teacher, operations, state = await self.run_demo(quiz_answers=["看它能不能发现已经发生的事"])
        self.assertEqual(
            [app for app, _ in operations],
            ["playback", "set", "record", "set", "playback", "playback", "set", "record", "set", "playback"],
        )
        self.assertIn(QUIZ.question, teacher.said[3])
        self.assertEqual(teacher.said[-1], "答对了，而且是自己想出来的，记得更牢。")
        entry = state["unknown::sec101-2.3"]
        self.assertEqual(entry["box"], 2)
        self.assertEqual(entry["due"], (date.today() + timedelta(days=2)).isoformat())

    async def test_quiz_hint_then_correct_keeps_the_review_box(self):
        with patch("tutor.HTTPConnection") as connect:
            self.stub_ollama(connect, LESSON.text)
            teacher, operations, state = await self.run_demo(
                quiz_answers=["不知道", "看它能不能发现已经发生的事"],
            )
        self.assertEqual(
            [app for app, _ in operations],
            [
                "playback", "set", "record", "set", "playback",  # question -> grounded answer
                "playback", "set", "record", "set",               # quiz asked, first (wrong) attempt
                "playback", "set", "record", "set",               # hint played, second (right) attempt
                "playback",                                        # praise
            ],
        )
        self.assertIn(QUIZ.hint, teacher.said[4])
        self.assertEqual(teacher.said[-1], "对的。借了提示才想起来，下次争取不用提示。")
        entry = state["unknown::sec101-2.3"]
        self.assertEqual(entry["box"], 1)
        self.assertEqual(entry["due"], date.today().isoformat())

    async def test_quiz_missed_twice_reveals_answer_and_resets_the_box(self):
        with patch("tutor.HTTPConnection") as connect:
            self.stub_ollama(connect, LESSON.text)
            teacher, operations, state = await self.run_demo(
                quiz_answers=["不知道", "还是不知道"],
                seed_state={"unknown::sec101-2.3": {"box": 3, "due": date.today().isoformat()}},
            )
        self.assertEqual(
            [app for app, _ in operations],
            [
                "playback", "set", "record", "set", "playback",  # question -> grounded answer
                "playback", "set", "record", "set",               # quiz asked, first (wrong) attempt
                "playback", "set", "record", "set",               # hint played, second (wrong) attempt
                "playback", "set", "record", "set",               # answer revealed, student restates
                "playback",                                        # closing
            ],
        )
        self.assertIn(QUIZ.reveal, teacher.said[-2])
        self.assertEqual(teacher.said[-1], "先记到这，下次再聊。")
        entry = state["unknown::sec101-2.3"]
        self.assertEqual(entry["box"], 1)
        self.assertEqual(entry["due"], date.today().isoformat())

    async def test_quiz_skipped_when_review_not_due(self):
        future = (date.today() + timedelta(days=5)).isoformat()
        with patch("tutor.HTTPConnection") as connect:
            self.stub_ollama(connect, LESSON.text)
            teacher, operations, state = await self.run_demo(
                seed_state={"unknown::sec101-2.3": {"box": 3, "due": future}},
            )
        self.assertEqual([app for app, _ in operations], ["playback", "set", "record", "set", "playback"])
        self.assertEqual(teacher.said[-1], f"根据{LESSON.label}。{LESSON.text}")
        self.assertEqual(state["unknown::sec101-2.3"]["due"], future)

    async def test_caller_id_keys_the_review_schedule(self):
        with patch("tutor.HTTPConnection") as connect:
            self.stub_ollama(connect, LESSON.text)
            _, _, state = await self.run_demo(caller_id="1001", quiz_answers=["看它能不能发现已经发生的事"])
        self.assertIn("1001::sec101-2.3", state)
        self.assertNotIn("unknown::sec101-2.3", state)


class FakeServer:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def serve_forever(self):
        pass
