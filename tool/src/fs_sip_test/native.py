"""Single-thread PJSUA2 adapter. Import/construct only inside the quiet worker."""

import gc
import re
import time
from pathlib import Path

from .models import Action, ErrorCode, Profile, SafeError, env_value, resolve_profile, sip_uri
from .storage import exclusive, media_file, wav_metrics


class NativePhone:
    def __init__(self, profile: Profile, emit, media_root: Path, output: Path):
        try:
            import pjsua2 as pj
        except (ImportError, OSError):
            raise SafeError(ErrorCode.NATIVE_UNAVAILABLE) from None
        self.pj = pj
        self.profile = profile
        self.emit = emit
        self.media_root, self.output = media_root, output
        self.ep = None
        self.account = None
        self.calls = {}
        self.retired = []
        self.registration = "unregistered"
        self.last_error = None
        self.pending_answers = []
        self.pending_transfers = {}
        self.release_media = []
        self._closing = False
        self.resolved = resolve_profile(profile)
        self._classes()
        try:
            self._start()
        except Exception:
            self.close()
            raise

    def _classes(self):
        pj, owner = self.pj, self

        class Account(pj.Account):
            def onRegState(self, prm):
                try:
                    info = self.getInfo()
                    if info.regIsActive:
                        owner.registration = "registered"
                    elif info.regStatus >= 300 and info.regStatus not in (401, 407):
                        owner.registration = "failed"
                    elif info.regStatus in (401, 407):
                        return
                    else:
                        owner.registration = "unregistered"
                    owner.emit(
                        "registration", state=owner.registration, sip_status=int(info.regStatus)
                    )
                except Exception:
                    owner.last_error = ErrorCode.NATIVE_ERROR

            def onIncomingCall(self, prm):
                try:
                    free = next(
                        (
                            slot
                            for slot in ("primary", "consult")[: owner.profile.max_calls]
                            if slot not in owner.calls or owner.calls[slot].state == "disconnected"
                        ),
                        None,
                    )
                    call = Call(self, prm.callId, free or "primary")
                    if free is None:
                        owner.retired.append(call)
                        op = pj.CallOpParam()
                        op.statusCode = 486
                        call.hangup(op)
                        return
                    if free in owner.calls:
                        owner.retired.append(owner.calls[free])
                    owner.calls[free] = call
                    call.state = "incoming"
                    call.seen_states.add("incoming")
                    owner.emit("call", slot=free, state="incoming")
                    ringing = pj.CallOpParam()
                    ringing.statusCode = 180
                    call.answer(ringing)
                    if owner.profile.auto_answer:
                        owner.pending_answers.append(
                            (time.monotonic() + owner.profile.answer_delay, call)
                        )
                except Exception:
                    owner.last_error = ErrorCode.NATIVE_ERROR

        class Call(pj.Call):
            def __init__(self, account, call_id=pj.PJSUA_INVALID_ID, slot="primary"):
                super().__init__(account, call_id)
                self.slot, self.state = slot, "idle"
                self.seen_states = {"idle"}
                self.media_state = "inactive"
                self.status, self.transfer_status = 0, 0
                self.transfer_final = False
                self.digits = ""
                self.player = None
                self.recorder = None
                self.record_path = None
                self.record_started = None
                self.record_metrics = {}
                self.play_done = True
                self.rx_cache = None
                self.audio_index = 0

            def onCallState(self, prm):
                try:
                    info = self.getInfo()
                    states = {
                        pj.PJSIP_INV_STATE_NULL: "idle",
                        pj.PJSIP_INV_STATE_CALLING: "calling",
                        pj.PJSIP_INV_STATE_INCOMING: "incoming",
                        pj.PJSIP_INV_STATE_EARLY: "ringing",
                        pj.PJSIP_INV_STATE_CONNECTING: "early",
                        pj.PJSIP_INV_STATE_CONFIRMED: "established",
                        pj.PJSIP_INV_STATE_DISCONNECTED: "disconnected",
                    }
                    self.state = states.get(info.state, "failed")
                    self.seen_states.add(self.state)
                    self.status = int(info.lastStatusCode)
                    if owner.calls.get(self.slot) is not self:
                        return
                    if self.state == "disconnected":
                        owner.cache_stats(self)
                        owner.release_media.append(self)
                    owner.emit("call", slot=self.slot, state=self.state, sip_status=self.status)
                except Exception:
                    owner.last_error = ErrorCode.NATIVE_ERROR

            def onCallMediaState(self, prm):
                try:
                    info = self.getInfo()
                    for media in info.media:
                        if media.type != pj.PJMEDIA_TYPE_AUDIO:
                            continue
                        self.audio_index = media.index
                        if media.status == pj.PJSUA_CALL_MEDIA_ACTIVE:
                            self.media_state = "active"
                        elif media.status in (
                            pj.PJSUA_CALL_MEDIA_LOCAL_HOLD,
                            pj.PJSUA_CALL_MEDIA_REMOTE_HOLD,
                        ):
                            self.media_state = "held"
                        else:
                            self.media_state = "inactive"
                        owner.emit("media", slot=self.slot, state=self.media_state)
                except Exception:
                    owner.last_error = ErrorCode.NATIVE_ERROR

            def onDtmfDigit(self, prm):
                # Use just one callback interface; onDtmfEvent may fire repeatedly per digit.
                digit = prm.digit
                if re.fullmatch(r"[0-9A-D*#]", digit):
                    if len(self.digits) >= 256:
                        owner.last_error = ErrorCode.EVENT_LIMIT
                        return
                    self.digits += digit
                    owner.emit("dtmf", slot=self.slot, value=float(len(self.digits)))

            def onCallTransferStatus(self, prm):
                self.transfer_status = int(prm.statusCode)
                self.transfer_final = bool(prm.finalNotify)
                owner.emit(
                    "transfer",
                    slot=self.slot,
                    sip_status=self.transfer_status,
                    passed=(200 <= self.transfer_status < 300) if self.transfer_final else None,
                )
                if self.transfer_final:
                    prm.cont = False

            def onCallTransferRequest(self, prm):
                prm.statusCode = 603

            def onCallRedirected(self, prm):
                return pj.PJSIP_REDIRECT_STOP

            def onCallReplaceRequest(self, prm):
                # A Replaces request is associated by PJSIP with this existing dialog.
                replacement = Call(owner.account, slot=self.slot)
                owner.retired.append(self)
                owner.calls[self.slot] = replacement
                prm.newCall = replacement

        class Player(pj.AudioMediaPlayer):
            def __init__(self, call):
                super().__init__()
                self.call = call

            def onEof2(self):
                self.call.play_done = True
                owner.emit("playback", slot=self.call.slot, passed=True)

        self.Account, self.Call, self.Player = Account, Call, Player

    def _start(self):
        pj, profile, data = self.pj, self.profile, self.resolved
        self.ep = pj.Endpoint()
        self.ep.libCreate()
        cfg = pj.EpConfig()
        cfg.uaConfig.threadCnt = 0
        cfg.uaConfig.mainThreadOnly = True
        cfg.uaConfig.maxCalls = profile.max_calls + 1
        cfg.logConfig.level = 0
        cfg.logConfig.consoleLevel = 0
        cfg.logConfig.msgLogging = False
        cfg.medConfig.noVad = True
        self.ep.libInit(cfg)
        self.ep.audDevManager().setNullDev()
        selected = f"{profile.codec}/8000/1"
        available = [item.codecId for item in self.ep.codecEnum2()]
        if selected not in available:
            raise SafeError(ErrorCode.CODEC_UNAVAILABLE)
        for codec in available:
            self.ep.codecSetPriority(codec, 255 if codec == selected else 0)
        transport = pj.TransportConfig()
        transport.port = profile.bind_port
        transport.boundAddress = profile.bind_address
        transport_type = {
            "udp": pj.PJSIP_TRANSPORT_UDP,
            "tcp": pj.PJSIP_TRANSPORT_TCP,
            "tls": pj.PJSIP_TRANSPORT_TLS,
        }[profile.transport]
        if profile.transport == "tls":
            transport.tlsConfig.verifyServer = True
            transport.tlsConfig.verifyClient = False
            if profile.ca_file:
                transport.tlsConfig.CaListFile = str(Path(profile.ca_file).resolve(strict=True))
        self.transport_id = self.ep.transportCreate(transport_type, transport)
        self.ep.libStart()
        config = pj.AccountConfig()
        domain = f"[{data['domain']}]" if ":" in data["domain"] else data["domain"]
        host = f"[{data['host']}]" if ":" in data["host"] else data["host"]
        scheme = "sips" if profile.transport == "tls" else "sip"
        config.idUri = f"{scheme}:{data['user']}@{domain}"
        server = f"{scheme}:{host}:{profile.server_port};transport={profile.transport}"
        config.regConfig.registrarUri = server if profile.registration_enabled else ""
        config.regConfig.registerOnAdd = profile.registration_enabled
        config.regConfig.timeoutSec = 120
        config.sipConfig.transportId = self.transport_id
        # Route via configured server while retaining the account's SIP domain.
        config.sipConfig.proxies.append(server + ";lr")
        if data["password"]:
            config.sipConfig.authCreds.append(
                pj.AuthCredInfo("digest", "*", data["auth_user"], 0, data["password"])
            )
        config.mediaConfig.transportConfig.port = profile.rtp_port
        config.mediaConfig.transportConfig.boundAddress = profile.bind_address
        self.account = self.Account()
        if profile.registration_enabled:
            self.registration = "registering"
        self.account.create(config)
        self.emit("registration", state=self.registration)
        self.emit("runtime", state="ready")

    def tick(self):
        self.ep.libHandleEvents(20)
        now = time.monotonic()
        for slot, (call, deadline, operation) in list(self.pending_transfers.items()):
            if call.transfer_final:
                del self.pending_transfers[slot]
                self.emit(
                    "action", slot=slot, op=operation, passed=200 <= call.transfer_status < 300
                )
            elif now >= deadline:
                del self.pending_transfers[slot]
                self.emit("error", slot=slot, op=operation, code=ErrorCode.TIMEOUT)
        for deadline, call in list(self.pending_answers):
            if now >= deadline:
                self.pending_answers.remove((deadline, call))
                if call.state in ("incoming", "ringing", "early"):
                    self.execute(Action(op="answer", slot=call.slot))
        for call in self.release_media:
            self.stop_media(call)
        self.release_media.clear()
        for call in self.calls.values():
            if call.record_started and now - call.record_started >= 60:
                self.stop_record(call)
                raise SafeError(ErrorCode.MEDIA_ERROR)
            if call.recorder and call.record_path.stat().st_size > 16 * 1024 * 1024:
                self.stop_record(call)
                raise SafeError(ErrorCode.MEDIA_ERROR)
        if sum(path.stat().st_size for path in self.output.glob("audio-*.wav")) > 32 * 1024 * 1024:
            raise SafeError(ErrorCode.MEDIA_ERROR)
        if self.last_error:
            error, self.last_error = self.last_error, None
            raise SafeError(error)

    def call(self, slot, established=False):
        call = self.calls.get(slot)
        if not call or call.state in ("idle", "disconnected", "failed"):
            raise SafeError(ErrorCode.INVALID_STATE)
        if established and call.state != "established":
            raise SafeError(ErrorCode.INVALID_STATE)
        return call

    def audio(self, call):
        if call.media_state != "active":
            raise SafeError(ErrorCode.INVALID_STATE)
        return call.getAudioMedia(call.audio_index)

    def execute(self, action: Action):
        pj = self.pj
        op = pj.CallOpParam(True)
        op.opt.audioCount, op.opt.videoCount = 1, 0
        if action.op == "register":
            if not self.profile.registration_enabled:
                raise SafeError(ErrorCode.INVALID_STATE)
            if self.registration != "registered":
                self.registration = "registering"
                self.account.setRegistration(True)
        elif action.op == "unregister":
            self.account.setRegistration(False)
        elif action.op == "dial":
            current = self.calls.get(action.slot)
            if current and current.state != "disconnected":
                raise SafeError(ErrorCode.INVALID_STATE)
            if action.slot == "consult" and self.profile.max_calls != 2:
                raise SafeError(ErrorCode.CAPACITY)
            if self.profile.registration_enabled and self.registration != "registered":
                raise SafeError(ErrorCode.INVALID_STATE)
            target = sip_uri(env_value(action.target_env))
            if self.profile.transport == "tls" and any(
                mode in target for mode in (";transport=udp", ";transport=tcp")
            ):
                raise SafeError(ErrorCode.INVALID_CONFIG)
            if current:
                self.retired.append(current)
            call = self.Call(self.account, slot=action.slot)
            self.calls[action.slot] = call
            call.state = "calling"
            call.seen_states.add("calling")
            call.makeCall(target, op)
        else:
            call = self.call(action.slot)
            if action.op == "answer":
                if call.state not in ("incoming", "ringing", "early"):
                    raise SafeError(ErrorCode.INVALID_STATE)
                op.statusCode = 200
                call.answer(op)
            elif action.op in ("hangup", "reject"):
                op.statusCode = 603 if action.op == "reject" else 0
                call.hangup(op)
            elif action.op in ("hold", "resume", "transfer", "attended_transfer"):
                self.call(action.slot, established=True)
                if action.op == "hold":
                    call.setHold(op)
                elif action.op == "resume":
                    op.opt.flag = pj.PJSUA_CALL_UNHOLD
                    call.reinvite(op)
                else:
                    if action.slot in self.pending_transfers:
                        raise SafeError(ErrorCode.INVALID_STATE)
                    call.transfer_status, call.transfer_final = 0, False
                    if action.op == "transfer":
                        call.xfer(sip_uri(env_value(action.target_env)), op)
                    else:
                        peer_slot = "consult" if action.slot == "primary" else "primary"
                        peer = self.call(peer_slot, established=True)
                        if call.media_state != "held":
                            raise SafeError(ErrorCode.INVALID_STATE)
                        call.xferReplaces(peer, op)
                    self.pending_transfers[action.slot] = (
                        call,
                        time.monotonic() + action.timeout,
                        action.op,
                    )
            elif action.op == "dtmf":
                self.audio(call)
                digits = self.digits(action)
                prm = pj.CallSendDtmfParam()
                prm.method = (
                    pj.PJSUA_DTMF_METHOD_RFC2833
                    if action.dtmf_mode == "rtp"
                    else pj.PJSUA_DTMF_METHOD_SIP_INFO
                )
                prm.digits = digits
                call.sendDtmf(prm)
            elif action.op == "play":
                audio = self.audio(call)
                path = media_file(self.media_root, action.file)
                wav_metrics(path)
                if call.player:
                    call.player.stopTransmit(audio)
                    call.player = None
                call.player = self.Player(call)
                call.play_done = False
                call.player.createPlayer(str(path), pj.PJMEDIA_FILE_NO_LOOP)
                call.player.startTransmit(audio)
            elif action.op == "record_start":
                audio = self.audio(call)
                if call.recorder:
                    raise SafeError(ErrorCode.INVALID_STATE)
                import secrets

                call.record_path = self.output / f"audio-{secrets.token_hex(6)}.wav"
                # Reserve securely; PJSUA opens this owner-only file to write its WAV header.
                with exclusive(call.record_path):
                    pass
                call.recorder = pj.AudioMediaRecorder()
                call.recorder.createRecorder(str(call.record_path))
                call.record_path.chmod(0o600)
                call.record_started = time.monotonic()
                audio.startTransmit(call.recorder)
                self.emit("recording", slot=call.slot, state="active")
            elif action.op == "record_stop":
                self.stop_record(call)
            else:
                raise SafeError(ErrorCode.INVALID_CONFIG)

    @staticmethod
    def digits(action):
        value = action.digits.get_secret_value() if action.digits else env_value(action.digits_env)
        if not re.fullmatch(r"[0-9A-D*#]{1,64}", value):
            raise SafeError(ErrorCode.INVALID_CONFIG)
        return value

    def stop_record(self, call):
        if call.recorder:
            if call.media_state == "active" and call.state != "disconnected":
                call.getAudioMedia(call.audio_index).stopTransmit(call.recorder)
            call.recorder = None
            gc.collect()
            call.record_started = None
            # Conference graph operations may finish on the media thread after stopTransmit.
            # Poll the stack while waiting for the WAV header to be finalized; never assert
            # on an open recorder's zero-frame header.
            deadline = time.monotonic() + 1
            while True:
                self.ep.libHandleEvents(20)
                try:
                    call.record_metrics = wav_metrics(call.record_path)
                    break
                except SafeError:
                    if time.monotonic() >= deadline:
                        raise
            self.emit("recording", slot=call.slot, state="stopped")

    def stop_media(self, call):
        self.stop_record(call)
        if call.player:
            if call.media_state == "active" and call.state != "disconnected":
                call.player.stopTransmit(call.getAudioMedia(call.audio_index))
            call.player = None
            gc.collect()

    def cache_stats(self, call):
        try:
            stats = call.getStreamStat(call.audio_index)
            call.rx_cache = float(stats.rtcp.rxStat.pkt)
        except Exception:
            # A stream may already have been destroyed by the stack; absence is explicit.
            pass

    def metric(self, action):
        if action.metric == "registration":
            return self.registration
        call = self.calls.get(action.slot)
        if not call:
            return "idle" if action.metric == "state" else None
        if action.metric == "state":
            return call.state
        if action.metric == "sip_status":
            return call.status
        if action.metric == "transfer_status":
            return call.transfer_status if call.transfer_final else None
        if action.metric == "dtmf":
            return call.digits
        if action.metric == "rx_packets":
            self.cache_stats(call)
            return call.rx_cache
        return call.record_metrics.get(action.metric)

    def close(self):
        if self._closing:
            return True
        self._closing = True
        clean = True
        if not self.ep:
            return clean
        try:
            for call in list(self.calls.values()) + self.retired:
                try:
                    self.stop_media(call)
                    if call.isActive():
                        call.hangup(self.pj.CallOpParam())
                except Exception:
                    clean = False
            if self.account and self.profile.registration_enabled:
                try:
                    self.account.setRegistration(False)
                except Exception:
                    clean = False
            end = time.monotonic() + 5
            while self.account and time.monotonic() < end:
                self.ep.libHandleEvents(20)
                active = any(call.isActive() for call in self.calls.values())
                if not active and (
                    not self.profile.registration_enabled or self.registration == "unregistered"
                ):
                    break
            else:
                if self.account:
                    clean = False
            self.pending_answers.clear()
            self.release_media.clear()
            self.calls.clear()
            self.retired.clear()
            call = None
            # The 2.17 shutdown API refuses deletion with active calls.
            if self.account:
                self.account.shutdown()
            self.account = None
            gc.collect()
            self.ep.libDestroy()
        except Exception:
            clean = False
        finally:
            self.resolved.clear()
            self.ep = None
        return clean
