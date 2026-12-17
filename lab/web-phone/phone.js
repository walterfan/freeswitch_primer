import { Web } from "/vendor/sip.js/index.js";
import { z } from "/vendor/zod/index.js";

const passwordSchema = z.string().min(32).max(128).regex(/^[0-9a-f]+$/);
const status = document.getElementById("status");
const connect = document.getElementById("connect");
const call = document.getElementById("call");
const hangup = document.getElementById("hangup");
const disconnect = document.getElementById("disconnect");
let phone;
let registered = false;

function reset() {
  registered = false;
  connect.disabled = false;
  call.disabled = true;
  hangup.disabled = true;
  disconnect.disabled = true;
}

document.getElementById("register").addEventListener("submit", async (event) => {
  event.preventDefault();
  const field = document.getElementById("password");
  const result = passwordSchema.safeParse(field.value);
  if (!result.success) {
    status.textContent = "Enter the hexadecimal SIP_PASSWORD from lab/.env.";
    return;
  }
  connect.disabled = true;
  try {
    phone = new Web.SimpleUser(`wss://${location.host}/sip`, {
      aor: "sip:1000@lab.invalid",
      reconnectionAttempts: 0,
      media: {
        constraints: { audio: true, video: false },
        remote: { audio: document.getElementById("remote-audio") }
      },
      userAgentOptions: {
        authorizationUsername: "1000",
        authorizationPassword: result.data,
        logLevel: "error",
        logConfiguration: false,
        transportOptions: { traceSip: false },
        sessionDescriptionHandlerFactoryOptions: {
          peerConnectionConfiguration: { iceServers: [] }
        }
      },
      delegate: {
        onRegistered() {
          registered = true;
          status.textContent = "Registered. Ready to call 9196.";
          call.disabled = false;
          disconnect.disabled = false;
        },
        onUnregistered() {
          registered = false;
          status.textContent = "Unregistered. Disconnect before retrying.";
          call.disabled = true;
          disconnect.disabled = false;
        },
        onCallAnswered() { status.textContent = "Echo call connected"; },
        onCallHangup() {
          status.textContent = "Call ended";
          call.disabled = !registered;
          hangup.disabled = true;
        },
        onServerDisconnect() { status.textContent = "Disconnected"; reset(); }
      }
    });
    field.value = "";
    await phone.connect();
    await phone.register();
  } catch {
    if (phone) await phone.disconnect().catch(() => {});
    status.textContent = "Registration failed. Check the password and service logs.";
    reset();
  }
});

call.addEventListener("click", async () => {
  call.disabled = true;
  hangup.disabled = false;
  status.textContent = "Calling 9196…";
  try {
    await phone.call("sip:9196@lab.invalid");
  } catch {
    status.textContent = "Call failed. Check microphone permission and RTP reachability.";
    call.disabled = !registered;
    hangup.disabled = true;
  }
});

hangup.addEventListener("click", async () => {
  try { await phone.hangup(); }
  catch { status.textContent = "Unable to hang up. Disconnect to close the phone."; }
});

disconnect.addEventListener("click", async () => {
  try {
    await phone.disconnect();
    phone = undefined;
    status.textContent = "Disconnected";
    reset();
  } catch { status.textContent = "Disconnect failed. Close this tab to stop the phone."; }
});
