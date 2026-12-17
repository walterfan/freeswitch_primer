"""The small subset of outbound FreeSWITCH ESL used by the demo."""

import asyncio
from pathlib import Path
import re
from urllib.parse import unquote
from uuid import uuid4


MAX_HEADERS = 32 * 1024
MAX_PAYLOAD = 256 * 1024
UUID_PATTERN = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


class ProtocolError(Exception):
    pass


class CallEnded(Exception):
    pass


def parse_headers(block: bytes) -> dict[str, str]:
    headers = {}
    for line in block.splitlines():
        if not line:
            break
        name, separator, value = line.partition(b":")
        if not separator:
            raise ProtocolError("invalid ESL header")
        # FreeSWITCH URL-encodes values in serialized channel events.
        headers[name.decode("ascii").lower()] = unquote(value.strip().decode("utf-8"))
    return headers


class Call:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.reader = reader
        self.writer = writer
        self.channel_id = ""
        self.caller_id = ""

    async def read_frame(self) -> tuple[str, dict[str, str]]:
        block = bytearray()
        while (line := await self.reader.readline()) not in (b"\n", b"\r\n"):
            if not line:
                raise CallEnded
            block.extend(line)
            if len(block) > MAX_HEADERS:
                raise ProtocolError("ESL headers too large")
        headers = parse_headers(bytes(block))
        size = headers.get("content-length", "0")
        if not re.fullmatch(r"[0-9]{1,6}", size) or int(size) > MAX_PAYLOAD:
            raise ProtocolError("invalid ESL frame size")
        body = await self.reader.readexactly(int(size))
        frame_type = headers.get("content-type", "")
        if frame_type == "text/disconnect-notice":
            raise CallEnded
        if frame_type == "text/event-plain":
            event = parse_headers(body)
            if event.get("unique-id") == self.channel_id and event.get("event-name") in (
                "CHANNEL_HANGUP", "CHANNEL_HANGUP_COMPLETE"
            ):
                raise CallEnded
            return frame_type, event
        return frame_type, headers

    async def send(self, command: str) -> None:
        self.writer.write(command.encode("ascii") + b"\n\n")
        await self.writer.drain()

    async def connect(self) -> None:
        async with asyncio.timeout(5):
            await self.send("connect")
            frame_type, headers = await self.read_frame()
            channel_id = headers.get("unique-id", "")
            if (
                frame_type != "command/reply"
                or not headers.get("reply-text", "").strip().startswith("+OK")
                or headers.get("control") != "single-channel"
                or headers.get("socket-mode") != "static"
                or headers.get("caller-destination-number") != "7700"
                or not UUID_PATTERN.fullmatch(channel_id)
            ):
                raise ProtocolError("unexpected outbound call")
            self.channel_id = channel_id
            self.caller_id = headers.get("caller-caller-id-number", "")
            await self.send("myevents")
            while True:
                frame_type, headers = await self.read_frame()
                if frame_type == "command/reply":
                    if not headers.get("reply-text", "").startswith("+OK"):
                        raise ProtocolError("myevents rejected")
                    break

    async def execute(self, app: str, argument: str, timeout: int) -> dict[str, str]:
        if self.reader.at_eof():
            raise CallEnded
        operation_id = str(uuid4())
        accepted = False
        complete = None
        async with asyncio.timeout(timeout):
            await self.send(
                f"sendmsg\ncall-command: execute\nexecute-app-name: {app}\n"
                f"execute-app-arg: {argument}\nevent-uuid: {operation_id}"
            )
            while not accepted or complete is None:
                frame_type, headers = await self.read_frame()
                if frame_type == "command/reply":
                    if not headers.get("reply-text", "").startswith("+OK"):
                        raise ProtocolError("dialplan application rejected")
                    accepted = True
                elif (
                    frame_type == "text/event-plain"
                    and headers.get("event-name") == "CHANNEL_EXECUTE_COMPLETE"
                    and headers.get("unique-id") == self.channel_id
                    and headers.get("application") == app
                    and headers.get("application-uuid") == operation_id
                ):
                    complete = headers
        return complete

    async def playback(self, path: Path) -> None:
        event = await self.execute("playback", str(path), timeout=35)
        if event.get("application-response") != "FILE PLAYED":
            raise ProtocolError("FreeSWITCH could not play WAV")
