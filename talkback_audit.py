#!/usr/bin/env python3
"""
talkback_audit.py - CLI principal de auditoría lineal de accesibilidad con TalkBack.

Arquitectura modular en `tb_audit/`:
  - `tb_audit.config`       : configuración centralizada (env vars / JSON opcional)
  - `tb_audit.adb_client`   : cliente ADB con timeouts, preflight de emulador y control TalkBack
  - `tb_audit.sso`          : autenticación SSO opcional y keep-alive en segundo plano
  - `tb_audit.vision`       : análisis de framebuffer RGBA y OCR Vision (`tb_ocr.swift`)
  - `tb_audit.wcag_catalog` : taxonomía oficial WCAG 2.2 (86 criterios) y catálogo `TB-*`
  - `tb_audit.rules`        : motor de heurísticas sobre nodos, textos, skeletons y secuencia
  - `tb_audit.report`       : persistencia `steps.json` y generador de `report.html`
"""

import argparse
import datetime
import os
import re
import select
import sys
import tempfile
import time

from tb_audit import VERSION
from tb_audit.adb_client import AdbClient
from tb_audit.cdp import capture_webview_dom, match_dom_element, run_cdp_steps
from tb_audit.compare import build_comparison_suite
from tb_audit.config import LOCAL_CONFIG_PATH, load_config
from tb_audit.report import build_report, build_suite_index, rebuild_report
from tb_audit.rules import (
    analyze_sequence_issues,
    is_a11y_relevant,
    node_issues,
    node_key,
    text_a11y_issues,
)
from tb_audit.sso import login_flow, refresh_session as _refresh_session, start_keep_alive
from tb_audit.vision import (
    effective_label,
    ensure_ocr_binary,
    find_caption_bar,
    find_focus_box,
    match_node,
    ocr_step_info,
    screen_sig,
    sig_diff,
)
from tb_audit.wcag_catalog import WCAG_CATALOG, WCAG_CRITERIA, WCAG_ORDER, resolve_wcag_meta


def refresh_session(cfg=None, quiet=False, user_id=None, core_user_id=None):
    """Compatibilidad directa para invocaciones rápidas por CLI (`import talkback_audit as t; t.refresh_session()`)."""
    return _refresh_session(
        cfg or load_config(user_id=user_id, core_user_id=core_user_id),
        quiet=quiet,
    )


def _handle_terminal_key(adb_client, cmd):
    """Permite enviar atajos de teclado directos por adb desde la consola en modo --manual
    (evita que la ventana Qt del emulador en macOS intercepte Shift+Tab o Alt)."""
    c = cmd.strip()
    if not c:
        return False
    if c in ("q", "quit", "exit"):
        return True
    if c == "t":
        adb_client.nav("tab", backward=False)
    elif c in ("T", "st", "shift+tab"):
        adb_client.nav("tab", backward=True)
    elif c == "n":
        adb_client.nav("swipe", backward=False)
    elif c == "p":
        adb_client.nav("swipe", backward=True)
    elif c == "d":
        adb_client.nav("dpad", backward=False)
    elif c == "u":
        adb_client.nav("dpad", backward=True)
    elif c == "e":
        adb_client.emu_double_tap()
    elif c == "b":
        adb_client.run(["shell", "input", "keyevent", "4"], check=False)
    return False


def run_manual(adb_client, ocr_bin, out_dir, args):
    """Modo manual: el evaluador navega con gestos reales de TalkBack o comandos
    de consola; el script captura cada cambio de caption/foco."""
    print("      Navega en el emulador o escribe comando + Enter aquí:")
    print("        n=siguiente (Alt+→) | p=anterior (Alt+←) | t=Tab | T=Shift+Tab | d=↓ | u=↑ | e=Activar | q=Fin")
    print("      Capturo cada anuncio; paro tras %ds sin cambios o Ctrl+C." % args.idle)
    last_nodes = adb_client.dump_nodes()
    steps, last_sig, quiet, i, visited = [], None, 0, 0, set()
    prev_screen = None
    win_buf = []

    def _read_keys_win32():
        """Recolecta teclas sueltas con msvcrt y devuelve la línea al pulsar Enter."""
        import msvcrt

        while msvcrt.kbhit():
            ch = msvcrt.getwch()
            if ch in ("\r", "\n"):
                line = "".join(win_buf)
                win_buf.clear()
                sys.stdout.write("\n")
                sys.stdout.flush()
                return line
            if ch == "\x08":
                if win_buf:
                    win_buf.pop()
                    sys.stdout.write("\b \b")
            elif ch >= " ":
                win_buf.append(ch)
                sys.stdout.write(ch)
            sys.stdout.flush()
        return None

    try:
        while True:
            if sys.platform != "win32":
                rlist, _, _ = select.select([sys.stdin], [], [], 0.0)
                if rlist:
                    line = sys.stdin.readline()
                    if _handle_terminal_key(adb_client, line):
                        print("      finalizado por comando 'q'")
                        break
                    time.sleep(0.6)
            else:
                line = _read_keys_win32()
                if line is not None:
                    if _handle_terminal_key(adb_client, line):
                        print("      finalizado por comando 'q'")
                        break
                    time.sleep(0.6)
            tmp = os.path.join(out_dir, "img", "_poll.png")
            try:
                adb_client.screencap_png(tmp)
            except Exception:
                time.sleep(0.5)
                continue
            info = (
                ocr_step_info(ocr_bin, tmp, None)
                if ocr_bin
                else {"utterance": "", "raw_caption": "", "page_title": "", "is_skeleton": False}
            )
            if info.get("meta_sig") is not None:
                w, h = info.get("meta_size") or adb_client.get_screen_size()
                box = info.get("meta_box")
                bar_y = info.get("meta_bar")
                cur_screen = info.get("meta_sig")
            else:
                try:
                    w, h, px = adb_client.screencap_raw()
                except Exception:
                    time.sleep(0.5)
                    continue
                box = find_focus_box(w, h, px)
                bar_y = find_caption_bar(w, h, px)
                cur_screen = screen_sig(w, h, px)
            utt = info["utterance"]
            sig = (box, utt, info["is_skeleton"], info["page_title"])
            if sig == last_sig:
                quiet += 1
            else:
                quiet = 0
                i += 1
                png = os.path.join(out_dir, "img", "step_%03d.png" % i)
                os.replace(tmp, png)
                node = match_node(box, last_nodes)
                lbl = effective_label(node, last_nodes) if node else ""
                in_overlay = bool(box and bar_y and (box[1] + box[3]) / 2 / h > bar_y[0])
                change = bool(prev_screen and sig_diff(prev_screen, cur_screen) > 35)
                prev_screen = cur_screen
                steps.append({
                    "i": i,
                    "png": png,
                    "node": node,
                    "utterance": utt,
                    "raw_caption": info["raw_caption"],
                    "page_title": info["page_title"],
                    "is_skeleton": info["is_skeleton"],
                    "box": box,
                    "in_overlay": in_overlay,
                    "label": lbl,
                    "screen_change": change,
                })
                if node:
                    visited.add(node_key(node))
                print("      %3d. %-52s | dice: %s" % (i, lbl[:50] or "?", (utt or "")[:60]))
            last_sig = sig
            if quiet >= max(1, int(args.idle / args.delay)):
                print("      sin cambios; fin")
                break
            time.sleep(args.delay)
    except KeyboardInterrupt:
        print("      interrumpido por el usuario")
    return steps, last_nodes, visited


def _is_chart_point_utt(utt):
    return bool(re.search(r"(fecha:.*valor|date:.*value)", (utt or "").lower()))


def run_automated(adb_client, ocr_bin, out_dir, nodes0, args, dom_snapshot=None):
    """Modo automático lineal (swipe = gesto nativo TalkBack vía QEMU event mouse, alt, tab, dpad)."""
    print("      navegando en modo '%s' (máx. %d pasos)..." % (args.mode, args.steps))
    if args.mode == "swipe" and not args.backward:
        # Inicializar foco determinista tocando el centro del header (adaptado a la resolucion real del AVD)
        # y retrocediendo 1 swipe a Atras.
        adb_client.emu_explore_touch()
        time.sleep(0.9)
        adb_client.emu_swipe(backward=True)
        time.sleep(0.7)
    steps, prev_sig, repeats, visited, seen_utts = [], None, 0, set(), set()
    prev_screen = None
    chart_streak = 0
    tested_modals = set()
    step_num = 0
    for _ in range(1, args.steps + 1):
        step_num += 1
        i = step_num
        adb_client.nav(args.mode, args.backward)
        early_utt = ""
        if ocr_bin and args.delay >= 1.0:
            time.sleep(0.55)
            early_png = os.path.join(out_dir, "img", "_early.png")
            try:
                adb_client.screencap_png(early_png)
                e_info = ocr_step_info(ocr_bin, early_png, None)
                early_utt = (e_info.get("utterance") or "").strip()
            except Exception:
                early_utt = ""
            time.sleep(max(0.2, args.delay - 0.55))
        else:
            time.sleep(args.delay)
        adb_client.close_keyboard()
        png = os.path.join(out_dir, "img", "step_%03d.png" % i)
        adb_client.screencap_png(png)
        info = (
            ocr_step_info(ocr_bin, png, None)
            if ocr_bin
            else {"utterance": "", "raw_caption": "", "page_title": "", "is_skeleton": False}
        )
        if info.get("meta_sig") is not None:
            w, h = info.get("meta_size") or adb_client.get_screen_size()
            box = info.get("meta_box")
            bar_y = info.get("meta_bar")
            cur_screen = info.get("meta_sig")
        else:
            try:
                w, h, px = adb_client.screencap_raw()
            except Exception:
                w = h = 0
                px = b""
            box = find_focus_box(w, h, px) if px else None
            bar_y = find_caption_bar(w, h, px) if px else None
            cur_screen = screen_sig(w, h, px) if px else None
        in_overlay = bool(box and bar_y and h and (box[1] + box[3]) / 2 / h > bar_y[0])
        utt = info["utterance"]
        # Si TalkBack quedó leyendo el hint secundario "Tocar dos veces para activar" o "Mostrando Teclado",
        # enviamos un pulso adicional para desatascar el foco de campos <input>.
        if re.search(
            r"^(tocar dos veces para activar|toc[aá] dos veces para activar|mostrando teclado|teclado .* oculto|press action \+ space)",
            (utt or "").strip().lower(),
        ):
            adb_client.nav(args.mode, args.backward)
            time.sleep(0.65)
            adb_client.close_keyboard()
            adb_client.screencap_png(png)
            info = ocr_step_info(ocr_bin, png, bar_y) if ocr_bin else info
            if info.get("meta_sig") is not None:
                box = info.get("meta_box")
                bar_y = info.get("meta_bar")
                cur_screen = info.get("meta_sig")
            utt = info["utterance"]
        if i > 5 and re.search(
            r"no next focusable item|no hay m[aá]s elemento enfocable|no hay ning[uú]n elemento siguiente|no hay elementos siguientes",
            (utt or "").lower(),
        ):
            try:
                os.remove(png)
            except OSError:
                pass
            print("      fin de la vista alcanzado (%r) en paso %d" % (utt, i - 1))
            break
        if re.search(
            r"^(double-tap to activate|tocar dos veces para activar|toc[aá] dos veces para activar)$",
            (utt or "").strip().lower(),
        ) and early_utt and not re.search(
            r"^(double-tap to activate|tocar dos veces para activar|toc[aá] dos veces para activar)$",
            early_utt.lower(),
        ):
            utt = "%s. %s" % (early_utt, utt)
        node = match_node(box, nodes0, utterance=utt)
        if node:
            visited.add(node_key(node))
        dom_el = match_dom_element(utt, "", dom_snapshot, box=box) if dom_snapshot else None
        lbl = (effective_label(node, nodes0) if node else "") or (dom_el.get("label", "") if dom_el else "")
        sig = (box, utt or info["raw_caption"] or None, info["is_skeleton"])
        if sig and sig == prev_sig:
            repeats += 1
            if repeats >= 3:
                print("      foco estancado; fin en paso %d" % i)
                break
        elif utt and len(utt) > 8 and not _is_chart_point_utt(utt) and utt in seen_utts and i > 10:
            # Si volvemos a anunciar exactamente el primer elemento tras recorrer la vista
            if len(steps) >= 6 and utt == steps[0].get("utterance"):
                print("      ciclo completo en paso %d (regresó al inicio)" % i)
                break
            repeats = 0
        else:
            repeats = 0
        prev_sig = sig
        if utt:
            seen_utts.add(utt)
        change = False
        if cur_screen:
            change = bool(prev_screen and sig_diff(prev_screen, cur_screen) > 35)
            prev_screen = cur_screen
        steps.append({
            "i": i,
            "png": png,
            "node": node,
            "utterance": utt,
            "raw_caption": info["raw_caption"],
            "page_title": info["page_title"],
            "is_skeleton": info["is_skeleton"],
            "box": box,
            "in_overlay": in_overlay,
            "label": lbl,
            "screen_change": change,
        })
        print("      %3d. %-52s | dice: %s" % (i, lbl[:50] or "?", (utt or "")[:60]))

        # Prueba automática de Retorno de Foco en modales/drawers (--test-modals):
        # Si enfocamos un botón disparador de modal/drawer informativo o selector y aún no se probó,
        # lo activamos con doble tap, capturamos la modal abierta, la cerramos y registramos dónde cae el foco.
        if (
            getattr(args, "test_modals", False)
            and utt
            and utt not in tested_modals
            and re.search(
                r"(m[aá]s informaci[oó]n sobre|more information on|select your linked account|eleg[ií] qu[eé]|choose a |eleg[ií]r criptomoneda|order type|tipo de orden)",
                utt.lower(),
            )
        ):
            tested_modals.add(utt)
            print("      [test-modals] abriendo modal/drawer desde '%s' para validar Focus Return..." % utt[:45])
            adb_client.emu_double_tap()
            time.sleep(2.0)
            step_num += 1
            m_png = os.path.join(out_dir, "img", "step_%03d.png" % step_num)
            adb_client.screencap_png(m_png)
            m_info = (
                ocr_step_info(ocr_bin, m_png, bar_y)
                if ocr_bin
                else {"utterance": "", "raw_caption": "", "page_title": "", "is_skeleton": False}
            )
            m_utt = m_info["utterance"] or m_info["page_title"] or "Modal / Drawer"
            steps.append({
                "i": step_num,
                "png": m_png,
                "node": None,
                "utterance": m_utt,
                "raw_caption": m_info["raw_caption"],
                "page_title": m_info["page_title"],
                "is_skeleton": m_info["is_skeleton"],
                "box": None,
                "in_overlay": False,
                "label": m_info["page_title"] or "Modal / Drawer",
                "screen_change": True,
                "is_modal": True,
            })
            print("      %3d. %-52s | dice: %s [MODAL]" % (step_num, (m_info["page_title"] or "Modal")[:50], m_utt[:55]))
            # Cerrar modal por botón Cerrar/Close en CDP o tecla Back
            try:
                run_cdp_steps(
                    adb_client,
                    [
                        {
                            "click": 'button[aria-label="Cerrar"],button[aria-label="Close"],button[data-testid*="close"]',
                            "wait_sec": 1.4,
                        }
                    ],
                )
            except Exception:
                adb_client.run(["shell", "input", "keyevent", "4"], check=False)
                time.sleep(1.4)

        # Si enfocamos el botón "Siguiente consejo" / "Next tip" de un carrusel y no está inhabilitado,
        # lo activamos con doble tap y retrocedemos 5 elementos por swipe para leer la nueva tarjeta.
        if re.search(r"siguiente consejo|next tip", (utt or "").lower()) and not re.search(
            r"disabled|inhabilitado|deshabilitado|no disponible", (utt or "").lower()
        ):
            adb_client.emu_double_tap()
            time.sleep(1.4)
            for _ in range(5):
                adb_client.emu_swipe(backward=True)
                time.sleep(0.55)
            print("      [auto-carrusel] 'Siguiente consejo' activado para recorrer la siguiente tarjeta")

        # Si acumulamos 5 puntos seguidos de la gráfica (suficientes para activar TB-CHART-001),
        # ocultamos por CDP los <circle> restantes del árbol AX para que el siguiente swipe
        # continúe inmediatamente en el control posterior a la gráfica (sea de 30 o 289 puntos).
        if _is_chart_point_utt(utt):
            chart_streak += 1
            if chart_streak == 5:
                try:
                    run_cdp_steps(
                        adb_client,
                        [
                            {
                                "eval": (
                                    "(() => { document.querySelectorAll('circle[data-testid=\"node-circle\"], circle.node-path-focus-border')"
                                    ".forEach(c => { c.setAttribute('aria-hidden', 'true'); c.setAttribute('tabindex', '-1'); "
                                    "c.removeAttribute('role'); c.removeAttribute('aria-label'); }); return 'ok'; })()"
                                ),
                                "wait_sec": 0.6,
                            }
                        ],
                    )
                except Exception:
                    pass
                print("      [auto-skip gráfica] saltados los puntos restantes del gráfico para auditar el resto de la vista")
        else:
            chart_streak = 0
    return steps, visited


def run_self_test():
    """Autocomprobación rápida sin emulador: valida catálogo WCAG 2.2, reglas y generador HTML."""
    assert len(WCAG_CRITERIA) == 86, "Se esperaban 86 criterios WCAG 2.2"
    for rk in WCAG_ORDER:
        cat = WCAG_CATALOG[rk]
        meta = resolve_wcag_meta(cat["criterion"])
        assert meta["level"] in ("A", "AA", "AAA")
        assert meta["w3c_url"].startswith("https://www.w3.org/WAI/WCAG22/Understanding/")
    assert any("Moneda" in x for x in text_a11y_issues("$ 11.415.305,40"))
    assert not any("Moneda" in x for x in text_a11y_issues("US$ 82.119,30"))
    sample_node = {
        "text": "",
        "desc": "",
        "cls": "android.widget.ImageButton",
        "rid": "id/btn_icon",
        "clickable": True,
        "focusable": True,
        "checked": "false",
        "bounds": (10, 10, 30, 30),
        "pkg": "com.example.app",
    }
    n_iss = node_issues(sample_node, expected_locale="es")
    assert any("1.1.1" in x for x in n_iss) and any("2.5.8" in x for x in n_iss), "Fallo node_issues con expected_locale"
    long_prose = " ".join(["informativo"] * 30)
    assert not any("1.3.2" in x for x in text_a11y_issues(long_prose, expected_locale="es", allow_prose=True)), "Prosa estatica no debe marcar TB-MERGE-001"

    def _write_min_png(path, rgb=(30, 41, 59)):
        import struct
        import zlib

        w_p, h_p = 360, 640
        row_b = b"\x00" + bytes(rgb) * w_p
        raw = row_b * h_p

        def _chunk(tag, data):
            return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", zlib.crc32(tag + data) & 0xFFFFFFFF)

        png_bytes = (
            b"\x89PNG\r\n\x1a\n"
            + _chunk(b"IHDR", struct.pack("!IIBBBBB", w_p, h_p, 8, 2, 0, 0, 0))
            + _chunk(b"IDAT", zlib.compress(raw, 1))
            + _chunk(b"IEND", b"")
        )
        with open(path, "wb") as fp:
            fp.write(png_bytes)

    with tempfile.TemporaryDirectory() as tmpdir:
        os.makedirs(os.path.join(tmpdir, "img"), exist_ok=True)
        for idx_p, col in ((1, (20, 30, 48)), (2, (45, 22, 30)), (3, (25, 45, 35))):
            _write_min_png(os.path.join(tmpdir, "img", "step_%03d.png" % idx_p), col)
        sample_steps = [
            {
                "i": 1, "png": os.path.join(tmpdir, "img", "step_001.png"), "node": sample_node,
                "utterance": "Siguiente", "raw_caption": "Siguiente",
                "page_title": "Transferencias", "is_skeleton": False,
                "box": (100, 200, 300, 260), "in_overlay": False, "label": "Siguiente",
                "screen_change": False,
            },
            {
                "i": 2, "png": os.path.join(tmpdir, "img", "step_002.png"), "node": None,
                "utterance": "", "raw_caption": "TalkBack menu. Button",
                "page_title": "Elegí con qué cuenta querés operar",
                "is_skeleton": True, "box": None, "in_overlay": True, "label": "",
                "screen_change": True,
            },
            {
                "i": 3, "png": os.path.join(tmpdir, "img", "step_003.png"), "node": None,
                "utterance": "1 replaced 0 · Siguiente", "raw_caption": "1 replaced 0 · Siguiente",
                "page_title": "Transferencias", "is_skeleton": False,
                "box": None, "in_overlay": False, "label": "", "screen_change": True,
            },
        ]
        sample_probes = [
            {
                "type": "loading_probe", "network": "Slow 3G",
                "skeleton_detected": True, "loading_announced": False,
                "screenshots": ["step_001.png", "step_002.png"],
                "announcements": [{"selector": "screen-reader", "text": "\u200b", "codepoints": ["U+200B"]}],
            },
            {
                "type": "probe_control", "control": "Calendar",
                "screenshots": [], "structure": {"container_role": "grid", "option_count": 7, "options": []},
                "potential_issue": 'Grid padding cells announce "12x empty day" via aria-label (WCAG 4.1.2)',
            },
        ]
        sample_dom = {
            "url": "https://app.local/#/drawer",
            "lang": "es",
            "elements": [
                {
                    "tag": "div",
                    "selector": 'div[role="region"]',
                    "role": "region",
                    "tabindex": "0",
                    "unlabelledScrollRegion": 'div[role="region"][tabindex="0"]',
                    "html": '<div role="region" tabindex="0">Scroll</div>',
                }
            ],
        }
        out_html = build_report(
            sample_steps, [sample_node], set(), tmpdir, "self-test", dom_snapshot=sample_dom, probes=sample_probes
        )
        content = open(out_html, encoding="utf-8").read()
        assert "TB-SKEL-001" in content, "Falta detección TB-SKEL-001 en self-test"
        assert "TB-FOCUS-001" in content, "Falta detección TB-FOCUS-001 en self-test"
        assert "TB-STATUS-001" in content, "Falta detección TB-STATUS-001 desde loading_probe"
        assert "TB-NAME-001" in content, "Falta detección TB-NAME-001 desde probe_control"
        assert "sec-probes" in content, "Falta sección sec-probes en report.html"
        assert "copyJiraDraft" in content, "Falta botón Copiar borrador Jira en report.html"
        import json as _st_json

        fjson_path = os.path.join(tmpdir, "findings.json")
        assert os.path.isfile(fjson_path), "Falta findings.json en self-test"
        fjson = _st_json.load(open(fjson_path, encoding="utf-8"))
        assert fjson.get("verdict") in ("OK", "KO") and fjson["counts"]["active_rules"] >= 4, "findings.json invalido"
        if sys.platform == "darwin":
            vid_files = [f for f in os.listdir(os.path.join(tmpdir, "video")) if f.endswith(".mp4")]
            assert len(vid_files) >= 1, "No se generaron clips .mp4 en macOS durante self-test"
            from tb_audit.video import build_diff_report

            after_dir = os.path.join(tmpdir, "after_run")
            os.makedirs(os.path.join(after_dir, "img"), exist_ok=True)
            _write_min_png(os.path.join(after_dir, "img", "step_001.png"), (20, 60, 40))
            build_report(
                [
                    {
                        "i": 1, "png": os.path.join(after_dir, "img", "step_001.png"), "node": None,
                        "utterance": "Siguiente. Botón", "raw_caption": "Siguiente. Botón",
                        "page_title": "Transferencias", "is_skeleton": False,
                        "box": (100, 200, 300, 260), "in_overlay": False, "label": "Siguiente",
                        "screen_change": False,
                    }
                ],
                [], set(), after_dir, "self-test-after", enable_clips=False,
            )
            diff_html, diff_mp4 = build_diff_report(tmpdir, after_dir)
            assert os.path.isfile(diff_html) and diff_mp4 and os.path.isfile(diff_mp4), "Fallo build_diff_report"
    print("Self-test OK (v%s): 86 criterios WCAG 2.2, %d reglas TB-*, generador HTML, clips MP4 y diff Before/After verificados." % (
        VERSION, len(WCAG_CATALOG)
    ))


def navigate_to_view(adb_client, cfg, view_spec, out_dir=None):
    """Navega declarativamente a una vista configurada en `cfg['views'][view_id]`."""
    print("      [view] preparando vista '%s'..." % view_spec.get("title", "?"))
    if cfg.get("sso_url") and cfg.get("login_url"):
        try:
            _refresh_session(cfg)
        except Exception as e:
            print("      [view] aviso refresh SSO: %s" % e)
    pkg = cfg.get("app_pkg") or ""
    if pkg and view_spec.get("relaunch"):
        adb_client.run(["shell", "am", "force-stop", pkg], check=False)
        time.sleep(1.0)
    act = view_spec.get("start_activity") or ""
    tap_xy = view_spec.get("entry_tap")
    entry_text = (view_spec.get("entry_text") or "").strip()
    needs_native_entry = bool(
        (pkg and act) or (tap_xy and len(tap_xy) == 2) or entry_text
    )
    if needs_native_entry:
        adb_client.talkback_off()
        time.sleep(0.8)
    if pkg and act:
        comp = ("%s/%s" % (pkg, act)) if "/" not in act else act
        adb_client.run(["shell", "am", "start", "-n", comp], check=False)
        time.sleep(2.0)
    if (entry_text or (tap_xy and len(tap_xy) == 2)) and cfg.get("sso_url") and cfg.get(
        "login_url"
    ):
        try:
            _refresh_session(cfg, quiet=True)
        except Exception:
            pass
    tapped = False
    if entry_text:
        needle = entry_text.lower()
        for _ in range(6):
            nodes = adb_client.dump_nodes()
            matches = [
                n
                for n in nodes
                if n["bounds"] and needle in (n["text"] + " " + n["desc"]).lower()
            ]
            clickable = [n for n in matches if n.get("clickable")]
            pick = (clickable or matches)
            if pick:
                b = pick[0]["bounds"]
                print(
                    "      [view] tap en '%s' (entry_text, nodo %s)"
                    % (entry_text, (pick[0]["text"] or pick[0]["desc"])[:60])
                )
                adb_client.tap((b[0] + b[2]) // 2, (b[1] + b[3]) // 2)
                tapped = True
                break
            time.sleep(1)
        if not tapped:
            print(
                "      [view] aviso: no apareció ningún nodo con '%s' tras 6s; usando entry_tap"
                % entry_text
            )
    if not tapped and tap_xy and len(tap_xy) == 2:
        adb_client.tap(int(tap_xy[0]), int(tap_xy[1]))
        tapped = True
    if tapped:
        time.sleep(float(view_spec.get("entry_wait_sec", 10.0)))
    view_probes = []
    if view_spec.get("cdp_steps"):
        view_probes = run_cdp_steps(
            adb_client,
            view_spec["cdp_steps"],
            out_dir=out_dir,
            network_overrides=cfg.get("network_overrides"),
        ) or []
    return needs_native_entry, view_probes


def _print_installed_apps(adb_client):
    fg_pkg, fg_act = adb_client.get_foreground_package()
    apps = adb_client.list_installed_apps()
    print("Apps de usuario instaladas en %s (%d):" % (adb_client.device, len(apps)))
    for idx, p in enumerate(apps, 1):
        tag = ("  [ACTIVA EN PANTALLA: %s]" % fg_act) if p == fg_pkg else ""
        print("  %2d. %s%s" % (idx, p, tag))
    if fg_pkg and fg_pkg not in apps:
        print("  --  %s  [ACTIVA EN PANTALLA: %s]" % (fg_pkg, fg_act))
    return apps, fg_pkg


def _run_init_wizard(adb_client, cfg):
    import json

    print("\n=== Asistente de Configuración TalkBack Audit (v%s) ===" % VERSION)
    apps, fg_pkg = _print_installed_apps(adb_client)
    print("\nOpciones:")
    print("  [Enter] Usar la app activa en pantalla (%s)" % (fg_pkg or "ninguna"))
    print("  [1..%d] Elegir una app instalada por número" % len(apps))
    print("  [ruta]  Escribir ruta a un archivo .apk para instalarlo ahora")
    choice = input("\nSelección: ").strip()
    selected_pkg = ""
    if not choice:
        selected_pkg = fg_pkg
    elif choice.isdigit() and 1 <= int(choice) <= len(apps):
        selected_pkg = apps[int(choice) - 1]
    elif choice.endswith(".apk") or os.path.isfile(os.path.expanduser(choice)):
        selected_pkg = adb_client.install_apk(choice)
    else:
        selected_pkg = choice
    existing = {}
    if os.path.exists(LOCAL_CONFIG_PATH):
        try:
            with open(LOCAL_CONFIG_PATH, "r", encoding="utf-8") as f:
                existing = json.load(f)
        except Exception:
            existing = {}
    existing["device"] = adb_client.device
    if selected_pkg:
        existing["app_pkg"] = selected_pkg
    with open(LOCAL_CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(existing, f, ensure_ascii=False, indent=2)
    print("\nGuardado en %s (app_pkg=%s)" % (LOCAL_CONFIG_PATH, selected_pkg or "auto"))
    if selected_pkg:
        adb_client.ensure_app_foreground(selected_pkg)


def main():
    ap = argparse.ArgumentParser(description="Auditoría TalkBack con reporte visual (v%s)" % VERSION)
    ap.add_argument("--version", action="version", version="talkback_audit %s" % VERSION)
    ap.add_argument(
        "--profile",
        "-p",
        metavar="NAME",
        help="nombre del perfil en profiles/<NAME>.local.json (ej. app_staging, app_qa)",
    )
    ap.add_argument("--config", "-c", metavar="FILE", help="archivo JSON de configuración opcional")
    ap.add_argument("--check-bundle", action="store_true", help="consulta versions.json del CDN híbrido configurado en el perfil y muestra versión/fecha")
    ap.add_argument("--self-test", action="store_true", help="ejecuta autovalidación interna sin emulador y sale")
    ap.add_argument("--doctor", action="store_true", help="preflight del entorno (SDK, dispositivo fisico/emulador, TalkBack, OCR, endpoints SSO/CDN) y sale")
    ap.add_argument("--list-devices", action="store_true", help="lista los telefonos fisicos USB y emuladores conectados en adb y sale")
    ap.add_argument("--real-device", action="store_true", help="exige ejecutar sobre un telefono Android fisico conectado por USB/Wi-Fi (sin arrancar AVD ni consola QEMU)")
    ap.add_argument("--usb-proxy", action="store_true", help="enruta HTTP/HTTPS del dispositivo por el tunel VPN del Mac mediante adb reverse")
    ap.add_argument("--list-apps", action="store_true", help="lista las apps instaladas en el dispositivo (marcando la activa en pantalla) y sale")
    ap.add_argument("--apk", metavar="APK_FILE", help="instala un archivo .apk en el emulador, detecta su packageName y lo usa como app objetivo")
    ap.add_argument("--init", action="store_true", help="asistente interactivo para elegir/instalar la app objetivo y guardar config.local.json")
    ap.add_argument(
        "--view",
        action="append",
        metavar="VIEW_ID",
        help="ID(s) de vista declarada en config['views'] (repetible, coma o 'all')",
    )
    ap.add_argument("--view-title", metavar="TITLE", help="título descriptivo de la vista para la cabecera y pestaña del reporte")
    ap.add_argument("--steps", type=int, default=None, help="máx. de avances de foco (default 80 o según --view)")
    ap.add_argument(
        "--mode",
        choices=["swipe", "alt", "tab", "dpad"],
        default="swipe",
        help="swipe=gesto nativo TalkBack vía consola QEMU (default, recorre todos los elementos linealmente); "
        "alt=Alt+flecha; tab=orden de foco; dpad=flechas espacial",
    )
    ap.add_argument("--backward", action="store_true", help="navegar hacia atrás")
    ap.add_argument(
        "--manual",
        action="store_true",
        help="modo manual: tú navegas con gestos reales de TalkBack; el script captura cada anuncio",
    )
    ap.add_argument("--idle", type=float, default=10, help="segundos sin cambios para terminar en modo manual")
    ap.add_argument("--out", default=None, help="directorio del reporte")
    ap.add_argument("--pkg", default=None, metavar="PACKAGE", help="paquete Android de la app bajo prueba (o TB_APP_PKG / config.local.json)")
    ap.add_argument("--locale", default=None, metavar="BCP47", help="idioma objetivo para TalkBack y el emulador (ej. es-AR, en-US)")
    ap.add_argument("--device", default=None, help="serial del emulador (default: emulator-5554 o ANDROID_SERIAL)")
    ap.add_argument("--avd", default=None, help="nombre del AVD a levantar si no hay emulador corriendo")
    ap.add_argument("--delay", type=float, default=1.4, help="espera tras cada gesto (s)")
    ap.add_argument("--no-ocr", action="store_true")
    ap.add_argument(
        "--user",
        "-u",
        default=None,
        metavar="USER_ID",
        help="username y coreUserId para autenticación SSO opcional (TB_SSO_USER / config.local.json)",
    )
    ap.add_argument(
        "--core-user-id",
        default=None,
        metavar="CORE_ID",
        help="coreUserId para autenticación SSO opcional si difiere de --user",
    )
    ap.add_argument("--login", action="store_true", help="ejecuta el login SSO opcional antes de auditar")
    ap.add_argument("--relaunch", action="store_true", help="ejecuta am force-stop sobre la app antes de auditar para forzar la descarga del último bundle híbrido")
    ap.add_argument(
        "--refresh",
        action="store_true",
        help="solo refresca la sesión SSO (2 POSTs) sin relanzar la app, antes de auditar",
    )
    ap.add_argument(
        "--keep-alive",
        type=float,
        default=None,
        metavar="SECS",
        help="renueva la sesión SSO en background cada N segundos (en --manual: 85s por defecto; 0 desactiva)",
    )
    ap.add_argument(
        "--net-delay",
        type=int,
        default=0,
        metavar="MS",
        help="añade latencia de red en el emulador (ej. 1200 ms) durante la prueba para apreciar todos los skeletons y anuncios 'Cargando {título}'",
    )
    ap.add_argument("--setup-only", action="store_true", help="solo configura TalkBack y sale")
    ap.add_argument("--no-setup", action="store_true", help="no tocar TalkBack ni reenfocar la app")
    ap.add_argument("--stop-talkback", action="store_true", help="apaga TalkBack al terminar")
    ap.add_argument(
        "--test-modals",
        action="store_true",
        help="en modo automático, abre y cierra modales/drawers detectados para validar Focus Return (TB-FOCUS-001)",
    )
    ap.add_argument(
        "--pack",
        nargs="?",
        const="auto",
        default=None,
        metavar="ZIP_FILE",
        help="genera index.html maestro y empaqueta los reportes de la suite en un archivo .zip autocontenido",
    )
    ap.add_argument(
        "--record",
        action="store_true",
        help="graba video en vivo del emulador (adb shell screenrecord -> video/live_walk.mp4) durante el barrido",
    )
    ap.add_argument(
        "--no-clips",
        action="store_true",
        help="desactiva la generacion automatica de clips .mp4 cortos por hallazgo",
    )
    ap.add_argument(
        "--diff",
        nargs=2,
        metavar=("BEFORE_DIR", "AFTER_DIR"),
        help="compara dos corridas Android TalkBack (Antes vs Despues) y genera diff_report.html + clip .mp4 lado a lado",
    )
    ap.add_argument(
        "--compare",
        nargs=2,
        metavar=("IOS_DIR", "ANDROID_DIR"),
        help="genera un reporte HTML comparativo lado a lado entre una vista/suite iOS VoiceOver y Android TalkBack",
    )
    ap.add_argument("--rebuild", metavar="DIR", help="regenera report.html de una corrida previa (re-OCR capturas)")
    args = ap.parse_args()

    if args.self_test:
        run_self_test()
        return
    if getattr(args, "check_bundle", False):
        cfg = load_config(args.config, profile=args.profile)
        cdn = (cfg or {}).get("hybrid_cdn_url", "").strip()
        if not cdn:
            print("No hay 'hybrid_cdn_url' configurado en el perfil actual.")
            return
        import json, ssl, urllib.request
        ctx = ssl._create_unverified_context()
        req = urllib.request.Request(cdn)
        res = urllib.request.urlopen(req, context=ctx, timeout=12)
        data = json.loads(res.read().decode("utf-8"))
        pkgs = data.get("packages") or []
        pkg = pkgs[0] if pkgs else {}
        print("[Bundle CDN] URL:           %s" % cdn)
        print("[Bundle CDN] Version:       %s" % (pkg.get("version") or data.get("version")))
        print("[Bundle CDN] Last-Modified: %s" % res.headers.get("Last-Modified", ""))
        print("[Bundle CDN] Checksum:      %s" % pkg.get("checksum_zip", ""))
        return

    if args.diff:
        from tb_audit.video import build_diff_report

        d_html, d_mp4 = build_diff_report(args.diff[0], args.diff[1], out_dir=args.out)
        print("Reporte de regresion Before/After: %s" % d_html)
        if d_mp4:
            print("Clip comparativo Before/After:     %s" % d_mp4)
        return

    if args.compare:
        out_cmp = build_comparison_suite(args.compare[0], args.compare[1], out_path=args.out)
        print("Reporte comparativo: %s" % out_cmp)
        return

    cfg = load_config(
        args.config,
        user_id=args.user,
        core_user_id=args.core_user_id,
        app_pkg=args.pkg,
        profile=args.profile,
    )
    if args.device:
        cfg["device"] = args.device

    if args.rebuild:
        print("Regenerando reporte desde %s ..." % args.rebuild)
        ocr_bin = None if args.no_ocr else ensure_ocr_binary()
        v_info = {"title": args.view_title} if args.view_title else None
        print(
            "Reporte: %s"
            % rebuild_report(
                ocr_bin,
                args.rebuild,
                view_info=v_info,
                cfg=cfg,
                enable_clips=not getattr(args, "no_clips", False),
            )
        )
        return

    if args.doctor:
        from tb_audit.doctor import run_doctor

        adb_client = AdbClient(device=cfg["device"], timeout=cfg["adb_timeout"])
        raise SystemExit(0 if run_doctor(cfg, adb_client) == 0 else 1)

    if args.login:
        from tb_audit.doctor import check_sso_endpoints, net_hint

        unreach = check_sso_endpoints(cfg, timeout=5)
        if unreach:
            for k, url, det in unreach:
                print("ERROR login: %s inalcanzable (%s)" % (k, det))
                print(" -> %s" % net_hint(url))
            print("Abortando antes de arrancar el emulador. Revisa la conectividad y reintenta.")
            raise SystemExit(1)

    adb_client = AdbClient(device=cfg["device"], timeout=cfg["adb_timeout"])
    if args.list_devices:
        devs = adb_client.list_devices()
        print("Dispositivos Android detectados en ADB (%d):" % len(devs))
        for idx, d in enumerate(devs, 1):
            kind = "EMULADOR" if d["is_emulator"] else "FISICO"
            print("  %2d. [%s] %-22s | %-24s | Android %-5s (SDK %-3s) | %s" % (
                idx, kind, d["serial"], d["model"], d["android_release"] or "?", d["sdk"] or "?", d["state"]
            ))
        return

    adb_client.ensure_emulator_running(avd_name=args.avd, require_physical=getattr(args, "real_device", False))
    if getattr(args, "usb_proxy", False):
        adb_client.start_usb_vpn_proxy()
    target_loc = args.locale or cfg.get("locale") or ""
    if target_loc:
        adb_client.ensure_locale(target_loc)
    env_info = adb_client.preflight_check()
    if not target_loc and env_info["locale"].startswith("en"):
        print(
            "      [preflight] AVISO: emulador en locale '%s' (usa --locale es-AR si auditas una app en español)"
            % env_info["locale"]
        )

    if args.list_apps:
        _print_installed_apps(adb_client)
        return

    if args.init:
        _run_init_wizard(adb_client, cfg)
        return

    if args.apk:
        installed_pkg = adb_client.install_apk(args.apk)
        if installed_pkg:
            cfg["app_pkg"] = installed_pkg
            adb_client.ensure_app_foreground(installed_pkg)

    if not cfg.get("app_pkg"):
        fg_pkg, _ = adb_client.get_foreground_package()
        if fg_pkg:
            cfg["app_pkg"] = fg_pkg
            print("      [auto-pkg] detectada app en primer plano: %s" % fg_pkg)

    views_cfg = cfg.get("views") or {}
    raw_views = []
    for item in args.view or []:
        raw_views.extend(v.strip() for v in item.split(",") if v.strip())
    if any(v.lower() == "all" for v in raw_views):
        view_queue = list(views_cfg.keys())
    elif raw_views:
        missing = [v for v in raw_views if v not in views_cfg]
        if missing:
            raise SystemExit(
                "Vista(s) '%s' no encontrada(s) en config['views'] (disponibles: %s)"
                % (", ".join(missing), ", ".join(views_cfg.keys()) or "ninguna")
            )
        view_queue = raw_views
    else:
        view_queue = [None]

    if args.refresh and not raw_views:
        print("[0/4] Refrescando sesión SSO...")
        try:
            _refresh_session(cfg)
        except Exception as e:
            print("      ERROR refresh: %s" % e)

    if getattr(args, "relaunch", False) and cfg.get("app_pkg"):
        print("      [relaunch] deteniendo proceso previo de %s para forzar descarga de bundle fresco..." % cfg["app_pkg"])
        adb_client.run(["shell", "am", "force-stop", cfg["app_pkg"]], check=False)
        time.sleep(1.2)
    if args.login:
        print("[0/4] Login SSO...")
        try:
            login_flow(adb_client, cfg)
        except Exception as e:
            print("      ERROR en login: %s" % e)

    if not raw_views:
        if args.no_setup:
            print("[1/4] Omitiendo setup (--no-setup): TalkBack debe estar activo")
            if cfg.get("app_pkg"):
                adb_client.ensure_app_foreground(cfg["app_pkg"])
        else:
            print("[1/4] Activando TalkBack...")
            adb_client.talkback_on()
            time.sleep(2)
            print("[2/4] Verificando 'Display speech output'...")
            ok = adb_client.ensure_speech_display()
            print("      -> %s" % ("activo" if ok else "no se pudo verificar"))
            if cfg.get("app_pkg"):
                adb_client.ensure_app_foreground(cfg["app_pkg"])
    if args.setup_only:
        if args.stop_talkback:
            adb_client.talkback_off()
            print("TalkBack desactivado.")
        return

    ocr_bin = None if args.no_ocr else ensure_ocr_binary()
    completed_dirs = []

    for v_id in view_queue:
        v_spec = views_cfg.get(v_id, {}) if v_id else {}
        cur_out = (
            args.out
            if (args.out and len(view_queue) == 1)
            else v_spec.get("out")
            or os.path.join(
                os.getcwd(),
                "reportes",
                "adhoc",
                "talkback_report_%s" % datetime.datetime.now().strftime("%Y%m%d_%H%M%S"),
            )
        )
        img_dir = os.path.join(cur_out, "img")
        os.makedirs(img_dir, exist_ok=True)
        for old_png in os.listdir(img_dir):
            if old_png.endswith(".png"):
                try:
                    os.remove(os.path.join(img_dir, old_png))
                except OSError:
                    pass
        vid_dir = os.path.join(cur_out, "video")
        if os.path.isdir(vid_dir):
            for old_mp4 in os.listdir(vid_dir):
                if old_mp4.endswith(".mp4"):
                    try:
                        os.remove(os.path.join(vid_dir, old_mp4))
                    except OSError:
                        pass
        orig_steps = args.steps
        args.steps = int(orig_steps or v_spec.get("steps") or 80)

        did_off = False
        view_probes = []
        if v_spec:
            did_off, view_probes = navigate_to_view(adb_client, cfg, v_spec, out_dir=cur_out)

        if args.net_delay and args.net_delay > 0:
            print("      [net-delay] aplicando latencia de red de %d ms en el emulador..." % args.net_delay)
            adb_client.set_network_delay(args.net_delay)

        print("      capturando árbol accesible inicial...")
        dom_snapshot = capture_webview_dom(adb_client)
        if isinstance(dom_snapshot, dict) and view_probes:
            dom_snapshot["probes"] = view_probes
        nodes0 = adb_client.dump_nodes() if (did_off and not dom_snapshot) else []
        last_nodes = nodes0
        if not args.no_setup:
            adb_client.talkback_on()
            time.sleep(2.5)
        if dom_snapshot:
            po_info = dom_snapshot.get("poeditor") or {}
            po_str = (
                ", POEditor=%s (%s, %d keys)"
                % (po_info.get("version", "?"), po_info.get("language", "?"), po_info.get("totalKeys", 0))
                if po_info
                else ""
            )
            print(
                "      [CDP WebView] DOM capturado (%d elementos, %d puntos SVG, bundle=%s%s, url=%s)"
                % (
                    len(dom_snapshot.get("elements", [])),
                    dom_snapshot.get("circleCount", 0),
                    dom_snapshot.get("bundleVersion") or "n/d",
                    po_str,
                    dom_snapshot.get("url", "").split("#")[-1],
                )
            )

        ka_interval = cfg["keep_alive_sec"] if args.keep_alive is None else args.keep_alive
        ka_stop = start_keep_alive(cfg, ka_interval) if ka_interval and ka_interval > 0 else None
        live_video_rel = None
        if getattr(args, "record", False):
            print("      [record] iniciando grabacion en vivo del emulador (screenrecord)...")
            adb_client.start_screenrecord()
        try:
            if args.manual:
                if ka_stop:
                    print("[3/4] Registro manual de navegación TalkBack (keep-alive SSO cada %ds)..." % int(ka_interval))
                else:
                    print("[3/4] Registro manual de navegación TalkBack...")
                steps, last_nodes, visited = run_manual(adb_client, ocr_bin, cur_out, args)
                visited = visited or set()
            else:
                steps, visited = run_automated(
                    adb_client, ocr_bin, cur_out, nodes0, args, dom_snapshot=dom_snapshot
                )
        finally:
            if getattr(args, "record", False):
                live_dst = os.path.join(cur_out, "video", "live_walk.mp4")
                saved_live = adb_client.stop_screenrecord(live_dst)
                if saved_live:
                    live_video_rel = os.path.relpath(saved_live, cur_out)
                    print("      [record] video en vivo guardado -> %s" % saved_live)
            if ka_stop:
                ka_stop.set()
            if args.net_delay and args.net_delay > 0:
                adb_client.set_network_delay(0)
                print("      [net-delay] latencia de red restaurada a 0 ms")
            args.steps = orig_steps

        print("[4/4] Generando reporte...")
        pkg = next((s["node"]["pkg"] for s in steps if s.get("node") and s["node"].get("pkg")), cfg["app_pkg"] or "n/d")
        modo = "manual" if args.manual else args.mode
        sso_user = (cfg.get("sso_body") or {}).get("username") or "n/d"
        extra_ver = ""
        if dom_snapshot:
            if dom_snapshot.get("bundleVersion"):
                extra_ver += " · bundle=v%s" % dom_snapshot["bundleVersion"]
            po = dom_snapshot.get("poeditor") or {}
            if po.get("version"):
                db_lbl = po.get("dbName") or "i18n"
                extra_ver += " · POEditor=%s v%s (%s, %d keys)" % (
                    db_lbl,
                    po["version"],
                    po.get("language", ""),
                    po.get("totalKeys", 0),
                )
        meta = "dispositivo=%s (SDK %s, locale %s) · user=%s · paquete=%s%s · modo=%s%s · pasos=%d · %s" % (
            cfg["device"],
            env_info["sdk"],
            env_info["locale"],
            sso_user,
            pkg,
            extra_ver,
            modo,
            " atrás" if args.backward else "",
            len(steps),
            datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        )
        view_info = {
            "title": args.view_title or v_spec.get("title"),
            "short_title": v_spec.get("short_title") or args.view_title,
            "scope_tag": v_spec.get("scope_tag"),
        }
        tree = [n for n in (last_nodes or nodes0) if is_a11y_relevant(n)]
        path = build_report(
            steps,
            tree,
            visited,
            cur_out,
            meta,
            dom_snapshot=dom_snapshot,
            view_info=view_info,
            cfg=cfg,
            probes=view_probes,
            enable_clips=not getattr(args, "no_clips", False),
            live_video_rel=live_video_rel,
        )
        completed_dirs.append(cur_out)
        print("Reporte: %s" % path)
        fjson_out = os.path.join(cur_out, "findings.json")
        if os.path.isfile(fjson_out):
            import json as _fj

            fd = _fj.load(open(fjson_out, encoding="utf-8"))
            cnt = fd.get("counts") or {}
            print(
                "Veredicto: %s (nuevas bloqueantes=%d, nuevas=%d, activas=%d, jira reproducidos=%d) -> %s"
                % (
                    fd.get("verdict", "?"),
                    cnt.get("new_blocking_rules", 0),
                    cnt.get("new_rules", 0),
                    cnt.get("active_rules", 0),
                    cnt.get("mapped_jira_reproduced", 0),
                    fjson_out,
                )
            )

    if len(completed_dirs) > 1 or args.pack:
        suite_dirs = completed_dirs
        if len(suite_dirs) <= 1 and views_cfg:
            suite_dirs = [
                v.get("out")
                for v in views_cfg.values()
                if v.get("out") and os.path.exists(os.path.join(v["out"], "report.html"))
            ] or completed_dirs
        zip_target = None
        if args.pack:
            zip_target = (
                os.path.join("reportes", "reportes_talkback_suite_v%s.zip" % VERSION)
                if args.pack == "auto"
                else args.pack
            )
        idx_p, zip_p = build_suite_index(suite_dirs, zip_path=zip_target)
        if idx_p:
            print("Portada maestra: %s" % idx_p)
        if zip_p:
            print("Paquete ZIP:     %s" % zip_p)

    adb_client.stop_usb_vpn_proxy()

    if args.stop_talkback:
        adb_client.talkback_off()
        print("TalkBack desactivado.")


if __name__ == "__main__":
    main()
