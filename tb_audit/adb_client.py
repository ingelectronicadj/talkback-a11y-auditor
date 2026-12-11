"""Cliente ADB tipado con timeouts, preflight de emulador y control de TalkBack."""

import os
import re
import socket
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from .config import TALKBACK_SVC, TB_PREFS_ACTIVITY


def find_sdk_root():
    """Resuelve la raíz del Android SDK multiplataforma:
    ANDROID_HOME > ANDROID_SDK_ROOT > ~/Library/Android/sdk (macOS) >
    %LOCALAPPDATA%\\Android\\Sdk (Windows) > ~/Android/Sdk (Linux)."""
    for env in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        root = os.environ.get(env)
        if root and os.path.isdir(root):
            return root
    if sys.platform == "win32":
        cand = os.path.join(
            os.environ.get("LOCALAPPDATA", os.path.expanduser("~/AppData/Local")),
            "Android",
            "Sdk",
        )
        if os.path.isdir(cand):
            return cand
    for cand in (
        os.path.expanduser("~/Library/Android/sdk"),
        os.path.expanduser("~/Android/Sdk"),
        os.path.expanduser("~/AppData/Local/Android/Sdk"),
    ):
        if os.path.isdir(cand):
            return cand
    return os.environ.get("ANDROID_HOME", os.path.expanduser("~/Library/Android/sdk"))


def sdk_bin(sdk_root, *parts):
    """Une `parts` bajo `sdk_root` añadiendo '.exe' en Windows y cayendo al PATH
    si el binario no existe en el SDK."""
    name = parts[-1] + (".exe" if sys.platform == "win32" else "")
    path = os.path.join(sdk_root, *parts[:-1], name)
    if os.path.exists(path):
        return path
    return parts[-1]


class AdbClient:
    """Encapsula todas las operaciones sobre adb y el emulador Android."""

    def __init__(self, device="emulator-5554", timeout=25):
        self.device = device
        self.timeout = timeout
        self._screen_size = None
        self._is_emu_cache = None
        self._usb_proxy_proc = None
        self._rec_proc = None
        self._rec_remote = None
        sdk_root = find_sdk_root()
        self.adb_bin = sdk_bin(sdk_root, "platform-tools", "adb")
        self.emulator_bin = sdk_bin(sdk_root, "emulator", "emulator")

    def list_devices(self):
        """Lista todos los dispositivos Android visibles en `adb devices -l` (fisicos USB/Wi-Fi y emuladores)."""
        out = subprocess.run(
            [self.adb_bin, "devices", "-l"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=10,
        ).stdout.decode("utf-8", "replace")
        devs = []
        for ln in out.splitlines():
            ln = ln.strip()
            if not ln or ln.startswith("List of devices") or ln.startswith("*"):
                continue
            parts = ln.split()
            if len(parts) < 2:
                continue
            serial, state = parts[0], parts[1]
            meta = dict(kv.split(":", 1) for kv in parts[2:] if ":" in kv)
            is_emu = serial.startswith("emulator-")
            model = meta.get("model", "").replace("_", " ")
            rel = ""
            sdk = ""
            if state == "device":
                qemu = subprocess.run(
                    [self.adb_bin, "-s", serial, "shell", "getprop", "ro.kernel.qemu"],
                    capture_output=True, text=True, timeout=5,
                ).stdout.strip()
                is_emu = is_emu or (qemu == "1")
                if not model:
                    model = subprocess.run(
                        [self.adb_bin, "-s", serial, "shell", "getprop", "ro.product.model"],
                        capture_output=True, text=True, timeout=5,
                    ).stdout.strip()
                rel = subprocess.run(
                    [self.adb_bin, "-s", serial, "shell", "getprop", "ro.build.version.release"],
                    capture_output=True, text=True, timeout=5,
                ).stdout.strip()
                sdk = subprocess.run(
                    [self.adb_bin, "-s", serial, "shell", "getprop", "ro.build.version.sdk"],
                    capture_output=True, text=True, timeout=5,
                ).stdout.strip()
            devs.append({
                "serial": serial,
                "state": state,
                "is_emulator": is_emu,
                "model": model or serial,
                "android_release": rel,
                "sdk": sdk,
            })
        return devs

    def is_emulator(self):
        """True si el dispositivo activo es un emulador Android (QEMU), False si es un telefono fisico."""
        if self._is_emu_cache is not None:
            return self._is_emu_cache
        if (self.device or "").startswith("emulator-"):
            self._is_emu_cache = True
            return True
        qemu = self.run(["shell", "getprop", "ro.kernel.qemu"], check=False).strip()
        self._is_emu_cache = qemu == "1"
        return self._is_emu_cache

    def ensure_emulator_running(self, avd_name=None, boot_timeout=120, require_physical=False):
        """Resuelve el dispositivo Android objetivo:
        - Si `require_physical=True` (--real-device): exige un telefono fisico conectado por USB/Wi-Fi.
        - En modo normal: usa el dispositivo fisico o emulador ya online, o arranca el AVD si no hay ninguno."""
        devs = self.list_devices()
        unauth = [d for d in devs if d["state"] == "unauthorized"]
        online = [d for d in devs if d["state"] == "device"]
        phys = [d for d in online if not d["is_emulator"]]

        if require_physical:
            if self.device and any(d["serial"] == self.device for d in phys):
                self._is_emu_cache = False
                return self.device
            if phys:
                self.device = phys[0]["serial"]
                self._is_emu_cache = False
                print("      [dispositivo fisico] conectado -> %s (%s, Android %s)" % (
                    phys[0]["model"], phys[0]["serial"], phys[0]["android_release"] or "?"
                ))
                return self.device
            if unauth:
                raise RuntimeError(
                    "Telefono fisico detectado (%s) pero pendiente de autorizar depuracion USB -> acepta el dialogo RSA en la pantalla del movil."
                    % unauth[0]["serial"]
                )
            raise RuntimeError(
                "No se detecto ningun telefono Android fisico en 'adb devices'. Conecta el movil por USB con 'Depuracion por USB' activa."
            )

        online_serials = [d["serial"] for d in online]
        if self.device in online_serials and not avd_name:
            self._is_emu_cache = None
            return self.device
        if online_serials and not avd_name:
            # Preferir telefono fisico conectado si el usuario no fijo serial ni --avd
            pick = phys[0] if phys else online[0]
            self.device = pick["serial"]
            self._is_emu_cache = pick["is_emulator"]
            return self.device
        if not avd_name:
            avds = (
                subprocess.run(
                    [self.emulator_bin, "-list-avds"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    check=False,
                    timeout=10,
                )
                .stdout.decode("utf-8", "replace")
                .splitlines()
            )
            avds = [a.strip() for a in avds if a.strip() and not a.startswith("INFO")]
            if not avds:
                raise RuntimeError("No se encontraron AVDs configurados en Android SDK.")
            avd_name = avds[0]
        print("      [emulador] iniciando AVD '%s'..." % avd_name)
        subprocess.Popen(
            [self.emulator_bin, "-avd", avd_name],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        subprocess.run([self.adb_bin, "wait-for-device"], check=False, timeout=boot_timeout)
        deadline = time.time() + boot_timeout
        while time.time() < deadline:
            b = self.run(["shell", "getprop", "sys.boot_completed"], check=False).strip()
            if b == "1":
                print("      [emulador] listo (%s)" % self.device)
                return self.device
            time.sleep(2)
        raise RuntimeError("Timeout esperando el arranque del emulador '%s'." % avd_name)

    def run(self, args, raw=False, check=True, timeout=None):
        cmd = [self.adb_bin, "-s", self.device] + list(args)
        r = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=check,
            timeout=timeout or self.timeout,
        )
        return r.stdout if raw else r.stdout.decode("utf-8", "replace")

    def preflight_check(self):
        """Verifica conectividad del emulador y devuelve metadatos del entorno (locale, API)."""
        out = subprocess.run(
            [self.adb_bin, "devices"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=10,
        ).stdout.decode("utf-8", "replace")
        online = any(
            ln.startswith(self.device + "\tdevice") for ln in out.splitlines()
        )
        if not online:
            raise RuntimeError(
                "El dispositivo '%s' no aparece online en 'adb devices'." % self.device
            )
        locale = (
            self.run(["shell", "getprop", "persist.sys.locale"], check=False).strip()
            or self.run(["shell", "getprop", "ro.product.locale"], check=False).strip()
            or "desconocido"
        )
        sdk = self.run(["shell", "getprop", "ro.build.version.sdk"], check=False).strip()
        model = self.run(["shell", "getprop", "ro.product.model"], check=False).strip()
        rel = self.run(["shell", "getprop", "ro.build.version.release"], check=False).strip()
        return {
            "device": self.device,
            "locale": locale,
            "sdk": sdk,
            "model": model,
            "android_release": rel,
            "is_emulator": self.is_emulator(),
        }

    def ensure_locale(self, target_locale):
        """Asegura que el idioma principal del emulador coincida con `target_locale` (ej. 'es-AR' o 'en-US').
        En dispositivo fisico no modifica ajustes globales del telefono del usuario (solo informa si difiere)."""
        if not target_locale:
            return None
        cur = self.run(["shell", "getprop", "persist.sys.locale"], check=False).strip()
        if not cur:
            cur = self.run(["shell", "settings", "get", "system", "system_locales"], check=False).strip().split(",")[0]
        if cur.lower().startswith(target_locale.lower()[:2]):
            return cur
        if not self.is_emulator():
            print("      [locale] telefono fisico en '%s' (no se altera automaticamente; cambia el idioma en Ajustes si necesitas '%s')" % (cur or "?", target_locale))
            return cur
        print("      [locale] cambiando idioma del emulador de '%s' a '%s'..." % (cur or "?", target_locale))
        self.talkback_off()
        self.run(["shell", "am", "start", "-a", "android.settings.LOCALE_SETTINGS"], check=False)
        time.sleep(2.0)
        nodes = self.dump_nodes()
        menu_btns = [
            n
            for n in nodes
            if (n.get("rid") or "").endswith("settingslib_menu_button") and n.get("bounds")
        ]
        if len(menu_btns) >= 2:
            b = menu_btns[1]["bounds"]
            self.tap((b[0] + b[2]) // 2, (b[1] + b[3]) // 2)
            time.sleep(1.2)
            nodes2 = self.dump_nodes()
            move_up = [
                n
                for n in nodes2
                if any(
                    w in ((n.get("text") or "") + " " + (n.get("desc") or "")).lower()
                    for w in ("arriba", "move up")
                )
                and n.get("bounds")
            ]
            if move_up:
                mb = move_up[0]["bounds"]
                self.tap((mb[0] + mb[2]) // 2, (mb[1] + mb[3]) // 2)
            else:
                self.tap(966, 1270)
            time.sleep(1.5)
            nodes3 = self.dump_nodes()
            ok_btn = [
                n
                for n in nodes3
                if (n.get("rid") or "").endswith("button1") and n.get("bounds")
            ]
            if ok_btn:
                ob = ok_btn[0]["bounds"]
                self.tap((ob[0] + ob[2]) // 2, (ob[1] + ob[3]) // 2)
                time.sleep(2.5)
        self.run(["shell", "am", "force-stop", "com.android.settings"], check=False)
        self.run(["shell", "am", "force-stop", "com.google.android.marvin.talkback"], check=False)
        new_loc = self.run(["shell", "getprop", "persist.sys.locale"], check=False).strip()
        print("      [locale] idioma activo -> %s" % (new_loc or target_locale))
        return new_loc or target_locale

    def _is_talkback_bound(self):
        dump = self.run(["shell", "dumpsys", "accessibility"], check=False)
        return "Bound services:{Service[" in dump or "TalkBack" in dump.split("Bound services:")[-1][:350]

    def talkback_on(self):
        self.run(["shell", "settings", "put", "secure", "enabled_accessibility_services", TALKBACK_SVC], check=False)
        self.run(["shell", "settings", "put", "secure", "accessibility_enabled", "1"], check=False)
        if not self._is_talkback_bound():
            if self.is_emulator():
                self.talkback_off()
                time.sleep(0.9)
                self.run(["shell", "settings", "put", "secure", "enabled_accessibility_services", TALKBACK_SVC], check=False)
                self.run(["shell", "settings", "put", "secure", "accessibility_enabled", "1"], check=False)
            else:
                print("      [dispositivo fisico] Activa TalkBack en el telefono (manten pulsados Subir+Bajar volumen 3 s o Ajustes > Accesibilidad > TalkBack)...")
                t0 = time.time()
                while time.time() - t0 < 45:
                    if self._is_talkback_bound():
                        print("      [dispositivo fisico] TalkBack detectado activo.")
                        break
                    time.sleep(1.5)

    def talkback_off(self):
        self.run(["shell", "settings", "delete", "secure", "enabled_accessibility_services"], check=False)
        self.run(["shell", "settings", "put", "secure", "accessibility_enabled", "0"], check=False)

    enable_talkback = talkback_on
    disable_talkback = talkback_off

    def start_usb_vpn_proxy(self, port=18888):
        """Levanta un proxy HTTP CONNECT local en el Mac y lo expone al telefono por USB (`adb reverse`)
        para que el dispositivo fisico pueda alcanzar entornos QA/PRE tras la VPN corporativa del Mac."""
        self.stop_usb_vpn_proxy()
        js = (
            'const http=require("http"),net=require("net");'
            'const s=http.createServer((q,r)=>{r.writeHead(502);r.end();});'
            's.on("connect",(q,c,h)=>{const [host,p]=(q.url||"").split(":");'
            'const u=net.connect(Number(p)||443,host,()=>{c.write("HTTP/1.1 200 Connection Established\\r\\n\\r\\n");'
            'if(h&&h.length)u.write(h);u.pipe(c);c.pipe(u);});'
            'u.on("error",()=>c.destroy());c.on("error",()=>u.destroy());});'
            f's.listen({int(port)},"127.0.0.1");'
        )
        self._usb_proxy_proc = subprocess.Popen(["node", "-e", js], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(0.4)
        self.run(["reverse", "tcp:%d" % port, "tcp:%d" % port], check=False)
        self.run(["shell", "settings", "put", "global", "http_proxy", "127.0.0.1:%d" % port], check=False)
        print("      [usb-proxy] tunel VPN USB activo en 127.0.0.1:%d (`adb reverse`)" % port)

    def stop_usb_vpn_proxy(self):
        if self._usb_proxy_proc is not None:
            self.run(["shell", "settings", "put", "global", "http_proxy", ":0"], check=False)
            self.run(["reverse", "--remove-all"], check=False)
            try:
                self._usb_proxy_proc.terminate()
            except Exception:
                pass
            self._usb_proxy_proc = None

    def tap(self, x, y):
        self.run(["shell", "input", "tap", str(x), str(y)])

    def input_text(self, text, clear=False, max_del=32):
        """Escribe texto en el campo enfocado escapando caracteres especiales del shell de Android (&, %, espacios)."""
        if clear:
            self.run(["shell", "input", "keyevent", "123"], check=False)
            for _ in range(max_del):
                self.run(["shell", "input", "keyevent", "67"], check=False)
        s = str(text or "").replace(" ", "%s")
        # Enviar en segmentos seguros cuando hay caracteres especiales de shell (&, %, ;, |, etc.)
        chunks = re.split(r"([&%;|()<>\"'])", s)
        for ch in chunks:
            if not ch:
                continue
            if ch in "&;|()<>\"'":
                self.run(["shell", "input", "text", "\\" + ch], check=False)
            else:
                self.run(["shell", "input", "text", ch], check=False)

    def dump_nodes(self):
        """Devuelve lista de nodos accesibles en pantalla (dicts con atributos), resiliente a animaciones activas."""
        try:
            self.run(["shell", "uiautomator", "dump", "/sdcard/_tb_audit.xml"], check=False)
        except subprocess.TimeoutExpired:
            try:
                subprocess.run(
                    self._base_cmd() + ["shell", "uiautomator", "dump", "--compressed", "/sdcard/_tb_audit.xml"],
                    capture_output=True,
                    timeout=8,
                )
            except Exception:
                print("      [WARN] uiautomator ocupado por animaciones en pantalla; continuando con CDP/OCR")
                return []
        try:
            xml = self.run(["shell", "cat", "/sdcard/_tb_audit.xml"], check=False)
        except subprocess.TimeoutExpired:
            return []
        nodes = []
        try:
            root = ET.fromstring(xml)
        except ET.ParseError:
            m = re.search(r"<\?xml.*", xml, re.S)
            if m:
                root = ET.fromstring(m.group(0))
            else:
                return nodes
        for el in root.iter("node"):
            b = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", el.get("bounds", ""))
            nodes.append({
                "text": el.get("text", ""),
                "desc": el.get("content-desc", ""),
                "cls": el.get("class", ""),
                "rid": el.get("resource-id", ""),
                "clickable": el.get("clickable") == "true",
                "focusable": el.get("focusable") == "true",
                "checked": el.get("checked", ""),
                "bounds": tuple(map(int, b.groups())) if b else None,
                "pkg": el.get("package", ""),
            })
        return nodes

    def ensure_speech_display(self):
        """Activa 'Display speech output' en TalkBack (captions en pantalla)."""
        cur_svc = self.run(
            ["shell", "settings", "get", "secure", "enabled_accessibility_services"],
            check=False,
        )
        was_on = TALKBACK_SVC in cur_svc
        if was_on:
            self.talkback_off()
            time.sleep(1)
        self.run(["shell", "am", "start", "-n", TB_PREFS_ACTIVITY], check=False)
        ok = False
        for _ in range(3):
            time.sleep(2)
            nodes = self.dump_nodes()
            sw = [n for n in nodes if n["cls"].endswith("Switch") and n["bounds"]]
            target = [n for n in nodes if "speech output" in n["text"].lower()]
            if not (target and sw):
                continue
            ty = (target[0]["bounds"][1] + target[0]["bounds"][3]) // 2
            cand = [
                s for s in sw if abs((s["bounds"][1] + s["bounds"][3]) // 2 - ty) < 120
            ]
            if not cand:
                continue
            s = cand[0]
            if s["checked"] == "true":
                ok = True
                break
            cx, cy = (s["bounds"][0] + s["bounds"][2]) // 2, ty
            self.run(
                ["shell", "input", "swipe", str(cx), str(cy), str(cx + 5), str(cy), "100"]
            )
            time.sleep(1.5)
            nodes = self.dump_nodes()
            sw2 = [
                n for n in nodes if n["cls"].endswith("Switch") and n["bounds"] == s["bounds"]
            ]
            if sw2 and sw2[0]["checked"] == "true":
                ok = True
                break
        if was_on:
            self.talkback_on()
            time.sleep(1.5)
        return ok

    def screencap_png(self, path):
        data = self.run(["exec-out", "screencap", "-p"], raw=True)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def screencap_raw(self):
        """Devuelve (w, h, bytes RGBA) del framebuffer crudo."""
        data = self.run(["exec-out", "screencap"], raw=True)
        for hdr in (16, 12):
            w = int.from_bytes(data[0:4], "little")
            h = int.from_bytes(data[4:8], "little")
            if len(data) - hdr == w * h * 4:
                return w, h, data[hdr:]
        raise RuntimeError("screencap raw: formato inesperado (%d bytes)" % len(data))

    def _emu_port(self):
        m = re.search(r"emulator-(\d+)", self.device or "")
        return int(m.group(1)) if m else 5554

    def get_screen_size(self):
        """Obtiene y cachea la resolucion fisica (w, h) del emulador via `wm size` (fallback 1344x2992)."""
        if self._screen_size:
            return self._screen_size
        try:
            out = self.run(["shell", "wm", "size"], check=False)
            m = re.search(r"(\d+)\s*x\s*(\d+)", out)
            if m:
                self._screen_size = (int(m.group(1)), int(m.group(2)))
                return self._screen_size
        except Exception:
            pass
        self._screen_size = (1344, 2992)
        return self._screen_size

    def start_screenrecord(self, remote_path="/sdcard/_tb_live.mp4", bit_rate=3000000, time_limit=180):
        """Inicia `adb shell screenrecord` en segundo plano para capturar video en vivo del emulador."""
        self.stop_screenrecord(local_path=None)
        self.run(["shell", "rm", "-f", remote_path], check=False)
        sw, sh = self.get_screen_size()
        scale = min(1.0, 1280.0 / max(1, sh))
        vw = max(360, int(sw * scale) // 2 * 2)
        vh = max(640, int(sh * scale) // 2 * 2)
        cmd = [
            self.adb_bin,
            "-s",
            self.device,
            "shell",
            "screenrecord",
            "--size",
            "%dx%d" % (vw, vh),
            "--bit-rate",
            str(int(bit_rate)),
            "--time-limit",
            str(int(min(180, max(5, time_limit)))),
            remote_path,
        ]
        self._rec_remote = remote_path
        self._rec_proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True

    def stop_screenrecord(self, local_path, remote_path=None):
        """Detiene limpiamente `screenrecord` con SIGINT (para escribir el atomo moov del MP4) y descarga el archivo."""
        rem = remote_path or self._rec_remote or "/sdcard/_tb_live.mp4"
        if self._rec_proc is not None:
            try:
                self.run(["shell", "pkill", "-SIGINT", "screenrecord"], check=False)
            except Exception:
                pass
            try:
                self._rec_proc.wait(timeout=4)
            except Exception:
                try:
                    self._rec_proc.terminate()
                except Exception:
                    pass
            self._rec_proc = None
            time.sleep(0.8)
        if not local_path:
            return None
        os.makedirs(os.path.dirname(os.path.abspath(local_path)), exist_ok=True)
        try:
            self.run(["pull", rem, local_path], check=False, timeout=30)
            self.run(["shell", "rm", "-f", rem], check=False)
            if os.path.isfile(local_path) and os.path.getsize(local_path) > 1024:
                return local_path
        except Exception:
            pass
        return None

    def emu_swipe(self, backward=False, y=None, steps=12, dur=0.10):
        """Avanza/retrocede linealmente en TalkBack:
        - En emulador: inyecta gesto swipe capacitivo por consola QEMU.
        - En telefono fisico USB: usa el Default Keymap oficial de TalkBack (`Alt + DPAD_RIGHT` / `Alt + DPAD_LEFT`),
          que recorre exactamente el mismo arbol de accesibilidad lineal sin requerir QEMU ni root."""
        if not self.is_emulator():
            self.run(["shell", "input", "keycombination", "57", "21" if backward else "22"], check=False)
            return
        sw, sh = self.get_screen_size()
        if y is None:
            y = int(sh * 0.47)
        x_lo, x_hi = int(sw * 0.185), int(sw * 0.815)
        x1, x2 = (x_hi, x_lo) if backward else (x_lo, x_hi)
        token_path = os.path.expanduser("~/.emulator_console_auth_token")
        token = open(token_path).read().strip() if os.path.exists(token_path) else ""
        s = socket.create_connection(("127.0.0.1", self._emu_port()), timeout=5)
        try:
            s.recv(1024)
            if token:
                s.sendall(("auth %s\n" % token).encode())
                s.recv(1024)
            for i in range(steps + 1):
                x = int(x1 + (x2 - x1) * i / steps)
                s.sendall(("event mouse %d %d 0 1\n" % (x, y)).encode())
                s.recv(256)
                time.sleep(dur / steps)
            s.sendall(("event mouse %d %d 0 0\n" % (x2, y)).encode())
            s.recv(256)
        finally:
            s.close()

    def emu_explore_touch(self, x=None, y=None):
        """Inyecta un gesto 'Explore by touch' (tocar y deslizar 24px durante ~320ms)
        por la consola QEMU del emulador; en telefono fisico es no-op seguro."""
        if not self.is_emulator():
            return
        sw, sh = self.get_screen_size()
        if x is None:
            x = int(sw * 0.50)
        if y is None:
            y = int(sh * 0.075)
        token_path = os.path.expanduser("~/.emulator_console_auth_token")
        token = open(token_path).read().strip() if os.path.exists(token_path) else ""
        s = socket.create_connection(("127.0.0.1", self._emu_port()), timeout=5)
        try:
            s.recv(1024)
            if token:
                s.sendall(("auth %s\n" % token).encode())
                s.recv(1024)
            for dx in range(0, 24, 3):
                s.sendall(("event mouse %d %d 0 1\n" % (int(x) + dx, int(y))).encode())
                s.recv(256)
                time.sleep(0.04)
            s.sendall(("event mouse %d %d 0 0\n" % (int(x) + 24, int(y))).encode())
            s.recv(256)
        finally:
            s.close()

    def emu_double_tap(self, x=None, y=None):
        """Activa el elemento actualmente enfocado en TalkBack:
        - En emulador: doble tap capacitivo real por consola QEMU.
        - En telefono fisico USB: atajo oficial de TalkBack (`Alt + ENTER`, keycodes 57 + 66)."""
        if not self.is_emulator():
            self.run(["shell", "input", "keycombination", "57", "66"], check=False)
            return
        sw, sh = self.get_screen_size()
        if x is None:
            x = int(sw * 0.50)
        if y is None:
            y = int(sh * 0.47)
        token_path = os.path.expanduser("~/.emulator_console_auth_token")
        token = open(token_path).read().strip() if os.path.exists(token_path) else ""
        s = socket.create_connection(("127.0.0.1", self._emu_port()), timeout=5)
        try:
            s.recv(1024)
            if token:
                s.sendall(("auth %s\n" % token).encode())
                s.recv(1024)
            for _ in range(2):
                s.sendall(("event mouse %d %d 0 1\n" % (x, y)).encode())
                s.recv(256)
                time.sleep(0.04)
                s.sendall(("event mouse %d %d 0 0\n" % (x, y)).encode())
                s.recv(256)
                time.sleep(0.08)
        finally:
            s.close()

    def nav(self, mode="swipe", backward=False):
        if mode == "swipe":
            self.emu_swipe(backward=backward)
        elif mode == "alt":
            self.run(["shell", "input", "keycombination", "57", "21" if backward else "22"])
        elif mode == "tab":
            if backward:
                self.run(["shell", "input", "keycombination", "59", "61"], check=False)
            else:
                self.run(["shell", "input", "keyevent", "61"])
        else:
            self.run(["shell", "input", "keyevent", "19" if backward else "20"])

    def close_keyboard(self):
        out = self.run(["shell", "dumpsys", "input_method"], check=False)
        if "mInputShown=true" in out:
            self.run(["shell", "input", "keyevent", "111"], check=False)
            time.sleep(0.6)
            out = self.run(["shell", "dumpsys", "input_method"], check=False)
            if "mInputShown=true" in out:
                self.run(["shell", "input", "keyevent", "4"], check=False)
                time.sleep(0.6)

    def set_network_delay(self, delay_ms=0):
        """Aplica latencia de red en el emulador (ms); en telefono fisico es no-op seguro."""
        if self.is_emulator():
            self.run(["emu", "network", "delay", str(int(delay_ms))], check=False)

    def get_foreground_package(self):
        """Devuelve (package_name, activity_name) de la app actualmente visible en primer plano."""
        cur = self.run(["shell", "dumpsys", "activity", "activities"], check=False)
        for pat in (
            r"topResumedActivity=ActivityRecord\{[^}]*\s+([a-zA-Z0-9_.]+)/([a-zA-Z0-9_.$]+)",
            r"mResumedActivity:\s*ActivityRecord\{[^}]*\s+([a-zA-Z0-9_.]+)/([a-zA-Z0-9_.$]+)",
        ):
            m = re.search(pat, cur)
            if m:
                return m.group(1), m.group(2)
        return "", ""

    def list_installed_apps(self):
        """Lista todos los paquetes de usuario (terceros) instalados en el emulador."""
        out = self.run(["shell", "pm", "list", "packages", "-3"], check=False)
        pkgs = []
        for ln in out.splitlines():
            ln = ln.strip()
            if ln.startswith("package:"):
                pkgs.append(ln.split("package:", 1)[1].strip())
        return sorted(pkgs)

    def _extract_apk_package_host(self, apk_path):
        """Intenta extraer el packageName de un archivo .apk usando aapt2/aapt del Android SDK."""
        import glob

        sdk_root = find_sdk_root()
        for tool in ("aapt2", "aapt"):
            if sys.platform == "win32":
                tool = tool + ".exe"
            matches = sorted(glob.glob(os.path.join(sdk_root, "build-tools", "*", tool)), reverse=True)
            if matches:
                try:
                    res = subprocess.run(
                        [matches[0], "dump", "badging", apk_path],
                        capture_output=True,
                        text=True,
                        timeout=15,
                    )
                    m = re.search(r"package:\s+name='([^']+)'", res.stdout)
                    if m:
                        return m.group(1)
                except Exception:
                    pass
        return ""

    def install_apk(self, apk_path):
        """Instala un archivo .apk en el emulador y devuelve su packageName detectado."""
        apk_abs = os.path.abspath(os.path.expanduser(apk_path))
        if not os.path.isfile(apk_abs):
            raise RuntimeError("No se encontró el archivo APK: %s" % apk_abs)
        before = set(self.list_installed_apps())
        pkg_hint = self._extract_apk_package_host(apk_abs)
        print("      [apk] instalando %s en %s ..." % (os.path.basename(apk_abs), self.device))
        subprocess.run(
            [self.adb_bin, "-s", self.device, "install", "-r", "-g", apk_abs],
            check=True,
            timeout=180,
        )
        after = set(self.list_installed_apps())
        added = sorted(after - before)
        pkg = pkg_hint or (added[0] if added else "")
        if pkg:
            print("      [apk] instalado correctamente -> paquete: %s" % pkg)
        else:
            print("      [apk] APK instalado (usa --list-apps para ver el paquete)")
        return pkg

    def dismiss_system_dialogs(self, rounds=3):
        """Cierra diálogos nativos iniciales del sistema Android tras instalar un APK
        (aviso de compatibilidad 16 KB page size y permisos de notificaciones en primer arranque)."""
        for _ in range(rounds):
            fg_pkg, fg_act = self.get_foreground_package()
            if fg_pkg not in ("android", "com.google.android.permissioncontroller", "com.android.permissioncontroller"):
                break
            nodes = self.dump_nodes()
            btn = [
                n
                for n in nodes
                if n.get("bounds")
                and (
                    (n.get("rid") or "").endswith("permission_allow_button")
                    or (n.get("rid") or "").endswith("button1")
                    or any(
                        w in (n.get("text") or "").lower()
                        for w in ("no volver a mostrar", "don't show again", "permitir", "allow", "aceptar", "ok")
                    )
                )
            ]
            if not btn:
                break
            b = btn[0]["bounds"]
            self.tap((b[0] + b[2]) // 2, (b[1] + b[3]) // 2)
            time.sleep(1.5)

    def ensure_app_foreground(self, app_pkg):
        if not app_pkg:
            return
        fg_pkg, _ = self.get_foreground_package()
        if fg_pkg != app_pkg:
            self.run(
                ["shell", "monkey", "-p", app_pkg, "-c", "android.intent.category.LAUNCHER", "1"],
                check=False,
            )
            time.sleep(2.5)
            self.dismiss_system_dialogs()


    def check_and_sync_hybrid_bundle(self, cfg, app_pkg=None, sync_to_device=True):
        """Consulta versions.json del CDN híbrido (si está configurado en cfg['hybrid_cdn_url']) y sincroniza en el dispositivo."""
        cdn_url = (cfg or {}).get("hybrid_cdn_url", "").strip()
        if not cdn_url:
            return None
        import io, json, ssl, urllib.request, zipfile
        ctx = ssl._create_unverified_context()
        try:
            req = urllib.request.Request(cdn_url)
            res = urllib.request.urlopen(req, context=ctx, timeout=12)
            last_mod = res.headers.get("Last-Modified", "")
            data = json.loads(res.read().decode("utf-8"))
            pkgs = data.get("packages") or []
            pkg_info = pkgs[0] if pkgs else {}
            ver = pkg_info.get("version") or data.get("version") or ""
            chk = pkg_info.get("checksum_zip") or ""
            feat = (cfg or {}).get("hybrid_feature", "crypto")
            print(f"      [Bundle CDN] url={cdn_url} -> version={ver} | Last-Modified={last_mod} | sha256={chk[:16]}...")
            if not sync_to_device or not app_pkg or not ver:
                return {"version": ver, "last_modified": last_mod, "checksum": chk}
            # Check what version is cached inside the Android app sandbox
            out = self.sh(f"run-as {app_pkg} ls files/hybrid/packages/{feat} files/hybrid/{feat} 2>/dev/null || true").strip()
            print(f"      [Bundle Android] caché local en {app_pkg}: {out.splitlines() if out else 'vacío'}")
            return {"version": ver, "last_modified": last_mod, "checksum": chk, "local_cached": out}
        except Exception as e:
            print(f"      [Bundle CDN] aviso al consultar {cdn_url}: {e}")
            return None
