"""Autenticación SSO opcional pre-prueba y renovación automática en background."""

import json
import re
import threading
import time
import urllib.request

from .doctor import friendly_net_error


def _post(url, body, headers=None, retries=2):
    import subprocess
    from urllib.parse import urlparse
    host = urlparse(url).hostname or ""
    cmd = ["curl", "-s", "-S", "--max-time", "20", "-X", "POST", url, "-H", "content-type: application/json"]
    for k, v in (headers or {}).items():
        cmd.extend(["-H", f"{k}: {v}"])
    cmd.extend(["-d", json.dumps(body)])
    try:
        out = subprocess.check_output(cmd, stderr=subprocess.STDOUT)
        if out.strip():
            return out
    except subprocess.CalledProcessError:
        try:
            dig = subprocess.check_output(["dig", "@10.4.10.208", "+short", host], text=True, timeout=5)
            ips = [ln.strip() for ln in dig.splitlines() if re.match(r"^\d+\.\d+\.\d+\.\d+$", ln.strip())]
        except Exception:
            ips = []
        if not ips:
            known_ips = {
                "st-api-auth-ar.pre.ae1.ar.hrz.corp": ["107.192.194.247", "107.192.195.98"],
                "st-authentication-service-ar.pre.ae1.ar.hrz.corp": ["107.144.217.160"],
            }
            ips = known_ips.get(host, [])
        if ips:
            cmd_res = cmd[:5] + ["--resolve", f"{host}:443:{ips[0]}"] + cmd[5:]
            return subprocess.check_output(cmd_res)
    h = {"content-type": "application/json"}
    h.update(headers or {})
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(), headers=h, method="POST"
    )
    last = None
    for attempt in range(retries + 1):
        try:
            return urllib.request.urlopen(req, timeout=20).read()
        except Exception as e:
            last = e
            if attempt < retries:
                time.sleep(3 * (attempt + 1))
    raise RuntimeError(friendly_net_error(last, url))


def refresh_session(cfg, quiet=False):
    """Ejecuta los 2 POSTs de autenticación (login + SSO) para refrescar la sesión en backend."""
    access = json.loads(_post(cfg["login_url"], cfg["login_body"]))["accessToken"]
    _post(cfg["sso_url"], cfg["sso_body"], {"accesstoken": access})
    if not quiet:
        u = cfg["sso_body"].get("username", "?")
        c = cfg["sso_body"].get("coreUserId", "?")
        print("      sesión SSO refrescada (username=%s, coreUserId=%s)" % (u, c))


def start_keep_alive(cfg, interval_sec):
    """Hilo daemon que renueva la sesión SSO cada `interval_sec` segundos."""
    stop_evt = threading.Event()

    def _worker():
        while not stop_evt.wait(interval_sec):
            try:
                refresh_session(cfg, quiet=True)
                print("      [keep-alive] sesión SSO renovada en background")
            except Exception as e:
                print("      [keep-alive] aviso: falló refresh (%s)" % e)

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    return stop_evt


def login_flow(adb_client, cfg):
    """Registra la sesión SSO en backend e introduce el token en la actividad de login de desarrollo."""
    app_pkg = cfg["app_pkg"]
    sso_token = cfg["sso_token"]
    adb_client.talkback_off()
    refresh_session(cfg, quiet=True)
    print("      sesión SSO registrada; lanzando app...")
    adb_client.run(["shell", "am", "force-stop", app_pkg], check=False)
    adb_client.run(
        ["shell", "monkey", "-p", app_pkg, "-c", "android.intent.category.LAUNCHER", "1"],
        check=False,
    )
    edit = []
    for _ in range(15):
        time.sleep(1)
        nodes = adb_client.dump_nodes()
        edit = [n for n in nodes if n["cls"].endswith("EditText") and n["bounds"]]
        if edit:
            break
    if not edit:
        print("      AVISO: no se encontró el campo de token")
        return
    print("      campo de token localizado (%d EditText en pantalla)" % len(edit))
    empty_edit = [n for n in edit if not n["text"].strip()]
    target_edit = empty_edit[0] if empty_edit else edit[0]
    b = target_edit["bounds"]
    adb_client.tap((b[0] + b[2]) // 2, (b[1] + b[3]) // 2)
    time.sleep(1)
    for _ in range(2):
        adb_client.run(["shell", "input", "text", sso_token])
        time.sleep(0.5)
        nodes = adb_client.dump_nodes()
        filled = [n for n in nodes if n["cls"].endswith("EditText")]
        if filled and filled[0]["text"].strip() == sso_token:
            break
        adb_client.run(["shell", "input", "keycombination", "113", "29"], check=False)
        time.sleep(0.3)
        adb_client.run(["shell", "input", "keyevent", "67"], check=False)
        time.sleep(0.3)
    print("      token escrito en pantalla de login")
    adb_client.close_keyboard()
    time.sleep(0.8)

    login_words = ("login", "log in", "iniciar", "entrar", "acceder", "continuar")

    def _login_candidates(nodes, field_bounds):
        exact = [
            n
            for n in nodes
            if n["bounds"] and n["text"].strip().lower() in login_words
        ]
        if exact:
            return exact
        clickable_label = [
            n
            for n in nodes
            if n["bounds"]
            and n["clickable"]
            and any(
                w in (n["text"] + " " + n["desc"] + " " + n.get("rid", "")).lower()
                for w in login_words
            )
        ]
        if clickable_label:
            return clickable_label
        return [
            n
            for n in nodes
            if n["bounds"]
            and n["clickable"]
            and n["bounds"][1] > field_bounds[3]
            and "button" in n["cls"].lower()
        ]

    logged_in = False
    for attempt in range(3):
        nodes = adb_client.dump_nodes()
        cands = _login_candidates(nodes, target_edit["bounds"])
        if not cands:
            time.sleep(1)
            continue
        n = cands[0]
        label = n["text"].strip() or n["desc"].strip() or n["cls"]
        b = n["bounds"]
        print("      tap en botón de login: %s" % label)
        adb_client.tap((b[0] + b[2]) // 2, (b[1] + b[3]) // 2)
        time.sleep(4)
        adb_client.close_keyboard()
        nodes = adb_client.dump_nodes()
        if not any(x["cls"].endswith("EditText") for x in nodes):
            logged_in = True
            break
        print("      reintento %d/3: pantalla de login sigue visible" % (attempt + 1))
    if not logged_in:
        print(
            "      AVISO: la pantalla de login no avanzó tras el tap "
            "(la sesión SSO puede haber expirado)"
        )
    cur = adb_client.run(["shell", "dumpsys", "activity", "activities"], check=False)
    m = re.search(r"topResumedActivity=.*?([\w.]+Activity)", cur)
    print("      tras login -> %s" % (m.group(1) if m else "?"))
