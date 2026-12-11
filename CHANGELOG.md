# Changelog - TalkBack Audit

Todas las mejoras relevantes de la herramienta de auditoría lineal de accesibilidad con TalkBack se registran en este archivo siguiendo [Keep a Changelog](https://keepachangelog.com/es-ES/1.0.0/) y [Semantic Versioning](https://semver.org/lang/es/).

## [0.14.0] - 2026-12-11

### Añadido
- **Soporte nativo completo para telefonos Android fisicos reales por USB/Wi-Fi (`tb_audit/adb_client.py`, `tb_audit/doctor.py`, `talkback_audit.py`)**:
  - Nuevos flags `--real-device` (exige telefono fisico conectado sin levantar AVD), `--list-devices` (inventario de moviles fisicos y emuladores con modelo, version de Android y estado de autorizacion RSA) y `--usb-proxy` (puente HTTP CONNECT por `adb reverse` para compartir la VPN corporativa del Mac con el movil fisico por cable USB).
  - Navegacion y activacion TalkBack sin consola QEMU en dispositivos fisicos (`is_emulator() == False`): conmuta automaticamente `emu_swipe` y `emu_double_tap` al Default Keymap oficial de TalkBack (`Alt + DPAD_RIGHT` / `Alt + DPAD_LEFT` y `Alt + ENTER`), permitiendo auditar cualquier movil comercial sin root y manteniendo compatibilidad completa con `--apk <archivo.apk>` (`adb install -r -g`), `--manual`, `--record` (`screenrecord`) e inspeccion CDP de WebViews hibridos.
  - Gestion tolerante de `WRITE_SECURE_SETTINGS` en telefonos comerciales: si el sistema restringe activar TalkBack por ADB, guia en consola para activarlo con los botones de volumen y espera automaticamente hasta detectar el servicio enlazado en `dumpsys accessibility`.

## [0.13.0] - 2026-12-09

### Añadido
- **Resolucion DNS sobre VPN corporativa (`tb_audit/doctor.py`, `tb_audit/sso.py`)**:
  - Cuando `socket.getaddrinfo` de macOS no propaga el resolver interno en dominios corporativos (`.hrz.corp`, `.ok-cloud.net`), resuelve via `dig` contra el DNS corporativo y ejecuta `curl --resolve` tanto en `--doctor` como en `sso.py`.
- **Unificacion de CLI y alias de cliente ADB (`talkback_audit.py`, `tb_audit/adb_client.py`)**:
  - Alias corto `-c` para `--config` y soporte de multiples vistas en una misma sesion (`--view v1,v2` o `--view v1 --view v2`).
  - Alias `enable_talkback` / `disable_talkback` sobre `AdbClient` usando `settings delete secure enabled_accessibility_services` (compatible con Android 15/16 SDK 36).

### Corregido
- **Eliminacion de fuga OCR cirilica sobre tarjetas con fondo claro (`tb_ocr_vision.swift`, `tb_audit/vision.py`)**:
  - Acota el aplanado de pixeles estrictamente a las filas detectadas del toast oscuro de TalkBack (`bandRows`), desactiva `automaticallyDetectsLanguage` en Apple Vision, exige `confidence >= 0.35` y limpia cualquier caracter cirilico residual del subtitulo.
- **Eliminacion de falsos positivos en `TB-MERGE-001`, `TB-TARGET-001` y `TB-NAME-001` (`tb_audit/rules.py`, `tb_audit/cdp.py`, `tb_audit/report.py`)**:
  - `TB-MERGE-001`: excluye parrafos y avisos legales estaticos legitimos mediante `is_prose_context`.
  - `TB-TARGET-001`: alinea el umbral de WCAG 2.2 AA (2.5.8) a `< 24x24 CSS px` (`23.5 px`) y respeta enlaces inline dentro de bloques de texto.
  - `TB-NAME-001` (`nestedSpanAria`): descarta `span[aria-label]` internos redundantes cuando el enlace o boton padre ya tiene texto accesible propio completo, y evita imputar el hallazgo al ultimo paso cuando no existe coincidencia textual ni de selector.

## [0.12.0] - 2026-11-19

### Añadido
- **Veredicto estructurado `findings.json` y limpieza automática de artefactos (`tb_audit/report.py`, `talkback_audit.py`)**:
  - Cada corrida y `--rebuild` emiten `findings.json` junto a `steps.json` y `report.html` (incluido en `--pack`) con `verdict` (`OK`/`KO` sobre hallazgos nuevos bloqueantes), `strict_verdict`, `raw_verdict`, `active_rules` (`unmapped_steps` frente a `mapped_jira_keys`) y `jira_regression`.
  - Limpieza automática de `img/*.png` y `video/*.mp4` previos antes de cada corrida y al regenerar clips de reglas.
- **Sonda declarativa `focus_restore_probe` en WebView CDP (`tb_audit/cdp.py`, `tb_audit/report.py`)**:
  - Valida la restauración de foco (WCAG 2.4.3, `TB-FOCUS-001`) al abrir y cerrar modales/drawers (`open_text`/`open_selector` -> `close_text`/`close_selector`), tomando 3 capturas (`screencap_png`), clip `.mp4` automático y tarjeta dedicada en `sec-probes`.
- **Ampliación de heurísticas en `tb_audit/rules.py`**: detección bidireccional de paradas duplicadas en `checkbox`/`switch` y etiquetas de acción en español filtradas en vistas `en-*`.

### Corregido
- **Resolución del diálogo activo real y reintento activo (`retry_sec`) en `click_text` (`tb_audit/cdp.py`)**: descarta popovers vacíos y nodos `aria-hidden`/`inert`, soporta `within_dialog_text` con fallback a `<main>` y reintenta durante la hidratación asíncrona de la vista.

## [0.11.0] - 2026-11-17

### Añadido
- **Evidencias cortas en video `.mp4` listas para Jira (`tb_video_avf.swift`, `tb_audit/video.py`, `tb_audit/report.py`)**:
  - Por cada regla `TB-*` con hallazgos (y sondas dinamicas con capturas), genera automaticamente un clip H.264 `.mp4` corto (4 a 11 s) en `video/<rule_id>_steps_<A>_<B>.mp4` usando `AVAssetWriter` nativo de macOS sin requerir `ffmpeg` externo, con banda HUD de paso, anuncio TalkBack y barra de progreso, incrustado en cada tarjeta ejecutiva de `report.html` con boton de descarga directa (desactivable con `--no-clips`).
  - Nueva opcion `--record`: inicia `adb shell screenrecord` escalado durante el barrido y descarga `video/live_walk.mp4` al finalizar la vista (incluido automaticamente al empaquetar suites con `--pack`).
  - Nuevo modo `--diff BEFORE_DIR AFTER_DIR`: compara dos corridas Android TalkBack (reglas resueltas, persistentes y nuevas) y genera `diff_report.html` junto con el clip comparativo lado a lado `video/before_after_comparison.mp4` para cierre de tickets.
- **Boton "Copiar borrador Jira (6 secciones)" en cada hallazgo de `report.html` (`tb_audit/report.py`)**: genera al portapapeles el texto estructurado con las 6 secciones corporativas (`Description` con snippet DOM limpio, `Current result`, `Expected result`, `How to reproduce`, `Impact` y `WCAG criteria applicable`).
- **Nuevas detecciones A11Y en WebView y secuencia bilingue (`tb_audit/cdp.py`, `tb_audit/rules.py`, `tb_audit/report.py`)**:
  - Deteccion de regiones con scroll `role="region" tabindex="0"` sin `aria-label` ni `aria-labelledby`, dialogos `role="dialog"` con `aria-labelledby` roto o dentro de subarbol `inert`/`aria-hidden`, contenedores `#selectorRowNContent` / `#selectorCardContentNContent` sin `aria-hidden="true"` y deteccion de doble/triple parada en pildoras y tarjetas selectoras tanto en ingles (`radio`) como en espanol (`boton de opcion` / `en el grupo, opcion`).

### Corregido
- **Firma de `node_issues(node, expected_locale="es")` (`tb_audit/rules.py`)**: corrige el `TypeError` al evaluar nodos nativos de `uiautomator` con `expected_locale` explicito y lo cubre en `--self-test`.
- **Captura unificada en una sola llamada `screencap -p` y coordenadas adaptativas de AVD (`tb_ocr_vision.swift`, `tb_audit/vision.py`, `tb_audit/adb_client.py`, `talkback_audit.py`)**: `tb_ocr` extrae en la misma pasada `FOCUS_BOX`, `CAPTION_BAR` y `SCREEN_SIG` evitando transferir ~16 MB crudos adicionales por paso en macOS, y `emu_swipe` / `emu_explore_touch` / `emu_double_tap` escalan sus coordenadas al `wm size` real del emulador.

## [0.10.2] - 2026-11-10

### Añadido
- **Flag `--relaunch` y soporte de `"relaunch": true` por vista (`talkback_audit.py`)**: ejecuta `adb shell am force-stop <app_pkg>` antes de abrir la aplicación para forzar la descarga del último bundle híbrido recién publicado en el CDN.
- **Helper `adb_client.input_text(text, clear=False)` (`tb_audit/adb_client.py`)**: escapa de forma segura caracteres especiales del shell de Android (`&`, `%`, espacios, `;`, `|`, paréntesis y comillas) y permite limpiar el campo antes de escribir contraseñas complejas.

### Corregido
- **Resiliencia de `dump_nodes()` ante `TimeoutExpired` de `uiautomator` (`tb_audit/adb_client.py`)**: cuando una vista tiene animaciones continuas (spinners/carruseles), reintenta una vez con `uiautomator dump --compressed` (timeout 8s) y si persiste continúa con CDP/OCR sin abortar la corrida.
- **Exclusión de descendientes `aria-hidden="true"` al calcular el nombre accesible en `DOM_EXTRACT_JS` (`tb_audit/cdp.py`) y refinamiento de `TB-CURR-001` (`tb_audit/rules.py`)**: evita concatenar el texto visual oculto (`<span aria-hidden="true">$ ...</span>`) junto al `<span data-testid="screen-reader">... pesos argentinos</span>` y no reporta `$` ambiguo cuando la cadena ya incluye `"pesos"` o `"dólares"`.

## [0.10.1] - 2026-11-06

### Añadido
- **Interceptor `network_overrides` en WebView con `mock_delay_ms` durante `loading_probe` (`tb_audit/cdp.py`, `talkback_audit.py`)**: inyecta mocks HTTP declarativos en `window.fetch` y aplica `mock_delay_ms` (`3200 ms` por defecto) mientras `loading_probe` está activo para retener y capturar skeletons de pasos intermedios (Step 2 / Step 3).

### Corregido
- **Selección del nodo `[aria-live]` activo, `clip-path: none !important` y restauración de `data-orig-style` al finalizar `loading_probe` (`tb_audit/cdp.py`)**: evita dejar el overlay verde del anunciador visible durante el barrido posterior de TalkBack y soporta múltiples regiones `aria-live` alternadas.
- **`spa_path` cede el control a los `150 ms` cuando el mismo paso incluye `loading_probe`** para capturar el skeleton desde el inicio, y `_connect_cdp_ws` descarta páginas `tiqcdn`/`utag` reintentando ante `EOFError` transitorio.

## [0.10.0] - 2026-11-04

### Añadido
- **Paridad de `cdp_steps` y sondas dinámicas `loading_probe` / `probe_control` en WebView (`tb_audit/cdp.py`, `talkback_audit.py`, `tb_audit/report.py`)**:
  - `run_cdp_steps` ahora soporta `spa_path`, `click_selector`, `type_selector`, `wait_for_text`, `wait_for_selector`, `wait_for_skeleton`, `loading_probe` (latencia de red + sondeo de `[role="status"]`/`[aria-live]` con codepoints + capturas `*_skeleton.png` y `*_announcer.png`) y `probe_control` (expansión + captura + dump ARIA del widget).
  - `click_text` y `probe_control` acotan primero al `[role="dialog"]` abierto, resuelven `<label>` -> `[role="combobox"]` via `htmlFor`/`aria-labelledby` y emiten `[WARN]` cuando un objetivo no se encuentra.
  - `tb_audit/report.py` renderiza la sección `sec-probes` en `report.html`, persiste `probes` en `steps.json` (restaurados en `--rebuild`) e inyecta automáticamente hallazgos `TB-STATUS-001` (WCAG 4.1.3) y `TB-NAME-001` (WCAG 4.1.2) cuando una sonda detecta un defecto.
- **Soporte de `macOS VoiceOver` en `--compare` (`tb_audit/compare.py`)** y copia de todas las imágenes `.png` de `img/` al empaquetar con `--pack` (`tb_audit/report.py`).

## [0.9.0] - 2026-11-03

### Añadido
- **`entry_text` en navegación de vistas (`talkback_audit.py`, `docs/configuration-and-profiles.md`, `config.example.json`)**:
  - Cada vista puede declarar `entry_text` para localizar el elemento de entrada por texto/content-desc en el árbol de uiautomator y tapear su centro, independiente de la resolución del emulador (prefiere nodos clickeables; reintenta ~6s).
  - `entry_tap` queda como fallback por coordenadas absolutas; el refresh de sesión SSO se ejecuta antes de la entrada con cualquiera de los dos métodos.

## [0.8.3] - 2026-11-03

### Corregido
- **Prioridad de candidatos en `--login` (`tb_audit/sso.py`)**: en v0.8.1 el matcher por "contiene" podia tapar el titulo de la pantalla (p. ej. "Dev Login") en vez del boton. Ahora el orden es: texto exacto (login/log in/iniciar/entrar/acceder/continuar) -> nodo clickeable que contenga la palabra -> Button clickeable debajo del campo.

## [0.8.2] - 2026-11-03

### Corregido
- **Reintentos con backoff en los POSTs de SSO (`tb_audit/sso.py`)**: `refresh_session` reintenta cada POST hasta 2 veces con esperas de 3s/6s antes de fallar, absorbiendo cortes intermitentes de VPN/red sin abandonar la corrida.

## [0.8.1] - 2026-11-03

### Corregido
- **`--login` robusto en pantallas de dev-login (`tb_audit/sso.py`)**:
  - El tap del botón de login ya no depende de `text == "login"` exacto: busca las variantes `login`/`log in`/`iniciar`/`entrar`/`acceder`/`continuar` en text + content-desc + resource-id, con fallback a un `Button` clickeable situado debajo del campo de token.
  - Reintenta hasta 3 veces cerrando el teclado entre intentos y verificando que la pantalla de login desapareció; si no avanza, avisa que la sesión pudo expirar.
  - Prefiere el EditText vacío cuando hay varios y añade prints de progreso por paso.

## [0.8.0] - 2026-11-03

### Añadido
- **`--doctor`: preflight completo del entorno (`tb_audit/doctor.py`, `talkback_audit.py`)**:
  - Verifica en un solo comando: Python >= 3.9, Android SDK y `adb` ejecutable, dispositivo online en `adb devices`, resolución del emulador vs `entry_tap` del perfil, app objetivo instalada (`pm list packages`), TalkBack presente en `dumpsys accessibility`, motor OCR disponible y reachability TCP de `login_url`/`sso_url`/`hybrid_cdn_url`.
  - Cada check imprime `[OK]`/`[WARN]`/`[FAIL]` con la acción correctiva (ej. instala Android Accessibility Suite, conecta la VPN, ajusta entry_tap).
- **Preflight de red automático en `--login`**: antes de arrancar el emulador, sondea los endpoints SSO/CDN del perfil y aborta con la causa probable (VPN desconectada, DNS corporativo, servicio caído) en lugar de arrancar el AVD y colgar 20s en `urlopen`.
- **Errores de red accionables (`tb_audit/sso.py`, `tb_audit/doctor.py` + helpers `*_sso_helper.py` locales)**: `friendly_net_error()` traduce `URLError`/`socket.gaierror`/`timeout`/`ConnectionRefused`/`HTTPError` a mensajes como `timeout conectando a X -> dominio interno: requiere VPN corporativa activa` en lugar del traceback crudo de urllib.

## [0.7.0] - 2026-11-03

### Añadido
- **Soporte completo de Windows 10/11 como SO anfitrión**:
  - **`tb_ocr.ps1` (nuevo)**: OCR nativo con `Windows.Media.Ocr` (WinRT) sin dependencias externas. Replica el aplanado de la barra de caption de TalkBack (pixels no blancos -> gris oscuro en la banda y: 0.845-0.936) mediante C# inline + `System.Drawing` y emite el mismo formato `x,y,w,h<TAB>texto` con coordenadas normalizadas top-left que `tb_ocr` (Vision/macOS).
  - **`ensure_ocr_binary()` multiplataforma (`tb_audit/vision.py`)**: ahora devuelve el comando OCR como lista de argumentos - `[tb_ocr]` en macOS o `[powershell, -NoProfile, -ExecutionPolicy, Bypass, -File, tb_ocr.ps1]` en Windows (con detección de `powershell.exe`/`pwsh.exe`).
  - **Resolución de Android SDK multiplataforma (`tb_audit/adb_client.py`)**: nuevo helper `find_sdk_root()` que prueba `ANDROID_HOME`, `ANDROID_SDK_ROOT`, `%LOCALAPPDATA%\Android\Sdk` (Windows), `~/Library/Android/sdk` (macOS) y `~/Android/Sdk` (Linux); `sdk_bin()` añade el sufijo `.exe` en Windows para `adb`/`emulator`/`aapt` con fallback a PATH.
  - **Entrada interactiva en Windows**: lectura de línea con eco vía `msvcrt` en los helpers SSO locales (`*_sso_helper.py`, no versionados) y en el modo `--manual` de `talkback_audit.py` (comandos n/p/t/T/d/u/e/q), sustituyendo a `select.select` que no funciona sobre stdin en Windows.
  - **`sdk_paths()` en los helpers SSO locales**: resolución unificada con `.exe` en Windows y preferencia por `%LOCALAPPDATA%\Android\Sdk`.

## [0.6.0] - 2026-10-29

### Añadido
- **Verificador y sincronizador de paquetes híbridos `--check-bundle` (`talkback_audit.py`, `tb_audit/adb_client.py`)**:
  - Consulta el manifiesto remoto `versions.json` (`hybrid_cdn_url`), muestra versión, fecha `Last-Modified` y `checksum_zip`, y verifica el caché local en el emulador Android.
- **Generador desplegable de plantilla de bug A11Y de 6 secciones en `report.html` y limpieza de atributos efímeros en snippets DOM (`tb_audit/report.py`)**.
- **Regex unificado de versión de bundle híbrido (`tb_audit/cdp.py`)**.

## [0.5.1] - 2026-10-28

### Añadido
- **Detección de `<input>` huérfanos que exponen únicamente su `placeholder` (`inputPlaceholderOnly` - WCAG 1.3.1 / 3.3.2)**.
- **Detección de selectores `role="combobox"` cuyo `aria-labelledby` omite el valor seleccionado (`comboboxMissingValue` - WCAG 4.1.2)**.
- **Detección de ilustraciones decorativas con `alt` genérico y `aria-hidden="false"` en banners informativos o de error (WCAG 1.1.1)**.

## [0.5.0] - 2026-10-28

### Añadido
- **Reglas W3C ACCNAME 1.2 para `aria-label` anidado en `<span>` sin `role` y detección de sufijos duplicados (`tb_audit/cdp.py`, `tb_audit/rules.py`, `tb_audit/report.py`)**:
  - Detecta controles `<button>` / `<a>` sin nombre accesible cuyo `aria-label` fue colocado en un `<span>` o `<div>` hijo sin `role`.
  - Detecta etiquetas `aria-label` que repiten al final un importe o unidad ya anunciado al inicio de la etiqueta.
- **Clasificador agnóstico de capa de origen en snippets DOM (`tb_audit/cdp.py`)**:
  - Distingue automáticamente entre `Origen: Diccionario i18n`, `Origen: Componente de Librería UI (Design System)` y `Origen: Código Front-End de la Vista`.
- **Comparador Tripartito Multiplataforma (`tb_audit/compare.py`)**:
  - Soporta comparar 2 o 3 plataformas simultáneamente (`Web Desktop NVDA` vs `Android TalkBack` vs `iOS VoiceOver`) auto-detectando cada plataforma desde `steps.json`.

## [0.4.0] - 2026-10-27

### Añadido
- **Comparador multiplataforma iOS VoiceOver vs Android TalkBack (`--compare`, `tb_audit/compare.py`)**:
  - Genera reportes HTML lado a lado (`comparison_ios_vs_android.html` y `comparison_index.html`) cruzando cada paso y selector DOM entre `WKWebView` (WebKit) y `Android WebView` (Chromium).
- **Verificación de enlace activo de `TalkBackService` y aislamiento de `uiautomator` (`tb_audit/adb_client.py`, `talkback_audit.py`)**:
  - `talkback_on()` verifica en `dumpsys accessibility` que `TalkBack` esté dentro de `Bound services:{...}`, forzando un ciclo `0 -> 1` si `uiautomator` lo desconectó.
  - Cuando existe un `WebView` con socket CDP activo, omite `uiautomator dump` para evitar desconexiones del servicio de accesibilidad.
- **Muestreo temprano de subtítulos y correlación DOM geométrica (`talkback_audit.py`, `tb_audit/cdp.py`)**:
  - Toma una lectura temprana a los `0.55s` tras cada swipe para conservar el nombre del control cuando la barra de subtítulos rota al hint `"Double-tap to activate"`.
  - Exporta `rect` (`getBoundingClientRect` escalado por `devicePixelRatio`) en `DOM_EXTRACT_JS` y lo usa como respaldo geométrico en `match_dom_element()`.
- **Nuevas heurísticas WCAG (`tb_audit/rules.py`, `tb_audit/report.py`)**:
  - Detección de doble parada en píldoras radio, inversión de orden de foco horizontal en barra de acciones y truncamiento de unidades/tickers monetarios respecto al DOM.

## [0.3.1] - 2026-10-22

### Añadido
- **Organización multi-app por perfiles (`profiles/<nombre>.local.json`) y flag `--profile` / `-p`**:
  - `resolve_profile_path()` en `tb_audit/config.py` permite organizar múltiples aplicaciones o entornos en `profiles/<app>.local.json` e invocarlos con `--profile <app>` (manteniendo compatibilidad con `--config`).
  - Salida por defecto para corridas sin `--out` movida a `reportes/adhoc/talkback_report_<timestamp>` para mantener limpia la raíz del proyecto.

## [0.3.0] - 2026-10-22

### Añadido
- **Detección de contenido y controles del DOM omitidos por TalkBack (`TB-UNREACH-001` - WCAG 1.3.1 / 2.1.1)**:
  - `analyze_unreachable_elements()` en `tb_audit/rules.py` cruza los elementos semánticos visibles del DOM activo con los anuncios reales de TalkBack, identificando etiquetas omitidas en filas repetidas de listas (`2 de 3`, `3 de 3` sin par de activos) o controles no alcanzados en el barrido, y renderiza la sección **Contenido / Controles del DOM Omitidos por TalkBack** en `report.html`.
- **Mapa de Jerarquía de Encabezados (`Outline H1-H6`) y regla `TB-HEAD-002` (WCAG 1.3.1 / 2.4.6)**:
  - `analyze_heading_hierarchy()` extrae la estructura `H1..H6` del DOM o del barrido nativo, valida la presencia de `<h1>`, detecta saltos de nivel (`H1 -> H3` sin `H2`) y encabezados ocultos (`screen-reader`) con párrafos extensos (`> 120` caracteres), y añade la sección visual **Mapa de Jerarquía de Encabezados** en el reporte HTML.
- **Prueba desatendida de Retorno de Foco en Modales y Drawers (`--test-modals` - `TB-FOCUS-001`)**:
  - En modo automático, al enfocar un botón disparador de modal/tooltip o selector de cuenta, lo activa con doble tap, captura la modal abierta, la cierra (`Cerrar` / `Close` / `BACK`) y evalúa automáticamente si el foco de TalkBack regresó al botón invocador.
- **Generador de Portada Maestra (`index.html`) y empaquetado `.zip` de suite (`--pack [ZIP_FILE]` y automático en `--view all`)**:
  - `build_suite_index()` en `tb_audit/report.py` construye el dashboard `index.html` con tarjetas de resumen para todas las vistas auditadas y genera el archivo `.zip` autocontenido listo para distribuir.

## [0.2.3] - 2026-10-22

### Añadido
- **Cambio automático de idioma del emulador (`--locale` y `"locale"` en el perfil JSON)**:
  - `AdbClient.ensure_locale(target_locale)` verifica el idioma activo de Android (`persist.sys.locale`) y, si difiere del idioma de la app bajo prueba (ej. `en-US` vs `es-AR`), reordena automáticamente el idioma preferido #1 en `LOCALE_SETTINGS` y reinicia TalkBack para limpiar la caché de roles de accesibilidad de Chromium (`heading 1` / `Button` / `link` vs `encabezado 1` / `Botón` / `vínculo`).
- **Selección de socket CDP por PID de la app activa y filtrado de WebViews de analítica (`tb_audit/cdp.py`)**:
  - Cuando coexisten varias aplicaciones con WebViews abiertos en el emulador, `_connect_cdp_ws` resuelve el `PID` del paquete en primer plano (`pidof <fg_pkg>`).
  - Filtra automáticamente WebViews secundarios en segundo plano (como contenedores de telemetría/tag managers `utag/` o `about:blank`) para conectarse siempre al WebView real de la vista.
- **Priorización de diccionarios `IndexedDB` de dominio y auditoría cruzada `en` <-> `es` (`tb_audit/cdp.py`)**:
  - Prioriza almacenes de traducciones de dominio (`> 30 keys`) sobre almacenes de configuración cortos (`CONFIG`) y detecta tanto textos en inglés sin localizar dentro de paquetes `es-*` como textos en español olvidados dentro de paquetes `en-*`.
- **Reglas y automatismos bilingües `es` / `en` (`tb_audit/rules.py`, `talkback_audit.py`)**:
  - Soporte bilingüe en `TB-CHART-001` y `[auto-skip gráfica]` (`Date: ..., Value: ...` y `Fecha: ..., Valor: ...`), avance automático de carruseles (`Next tip` y `Siguiente consejo`), detección de enlaces duplicados en `TB-LINK-001` (`Learn more. Learn more...` y `Saber más. Saber más...`) y evaluación de `TB-LANG-001` / `TB-CURR-001` sensible al idioma esperado de la vista.
- **Auto-cierre de diálogos de sistema tras instalar un `.apk` (`AdbClient.dismiss_system_dialogs`)**:
  - Cierra automáticamente en primer arranque el aviso de compatibilidad de página de 16 KB de Android 15/16 (`No volver a mostrar` / `Don't show again`) y el diálogo de permiso de notificaciones (`Permitir` / `Allow`).

### Corregido
- **Aislamiento de perfiles al usar `--config <archivo.json>` (`tb_audit/config.py`, `tb_audit/report.py`)**:
  - Pasar `--config` ahora carga exclusivamente el archivo indicado sin mezclar claves de `config.local.json`, y propaga el objeto `cfg` a `build_report` y `rebuild_report`.
- **Corrección de atributo `self.adb_bin` en `AdbClient.install_apk` (`tb_audit/adb_client.py`)**.

## [0.2.2] - 2026-10-21

### Añadido
- **Facilitadores de onboarding para cualquier aplicación Android (`talkback_audit.py`, `tb_audit/adb_client.py`)**:
  - `--apk <archivo.apk>`: instala el APK en el emulador (`adb install -r`), extrae automáticamente su `packageName` (vía `aapt2`/`aapt` o diferencial de paquetes), lanza la aplicación y la audita sin necesidad de conocer el nombre del paquete.
  - `--list-apps`: lista numerada de todas las aplicaciones de usuario instaladas en el emulador (`pm list packages -3`), indicando cuál se encuentra actualmente activa en pantalla (`[ACTIVA EN PANTALLA]`).
  - `--init`: asistente interactivo en terminal para elegir una app instalada o instalar un `.apk` y generar/actualizar `config.local.json` automáticamente.
  - **Auto-detección de paquete en primer plano (`get_foreground_package`)**: cuando no se especifica `--pkg` ni existe `config.local.json`, detecta automáticamente la aplicación abierta en pantalla (`topResumedActivity`).

## [0.2.1] - 2026-10-21

### Añadido
- **Perfiles declarativos de navegación a vistas (`--view <id|all>` y `--view-title`)**:
  - Permite declarar en `config.local.json` (`views`) cómo llegar a cada pantalla de cualquier aplicación Android (`start_activity`, `entry_tap` y pasos declarativos `cdp_steps` de tipo `click`, `click_text`, `hash` o `eval`), ejecutando una vista individual (`--view landing`) o toda la suite (`--view all`).
  - Suspende temporalmente TalkBack durante la navegación previa de preparación, captura el árbol nativo y el DOM/IndexedDB en frío sin interferencia del servicio de accesibilidad, y activa TalkBack justo al iniciar el barrido lineal.
- **Identificación automática del título de vista y ruta en el reporte HTML (`tb_audit/report.py`, `tb_audit/cdp.py`)**:
  - Extrae automáticamente el encabezado `<h1>` y el hash/ruta de la vista para mostrarlos en el `<title>` de la pestaña del navegador (facilitando distinguir múltiples reportes abiertos simultáneamente) y en un banner destacado `.view-banner` dentro de la cabecera del reporte.
  - Selectores DOM enriquecidos con el `data-testid` del contenedor padre (`div[data-testid="..."] > p[data-testid="text"]`) cuando el nodo hijo tiene un `data-testid` genérico.
  - Salto instantáneo de gráficas (`[auto-skip gráfica]`) vía CDP tras capturar los primeros 5 puntos (`TB-CHART-001`), permitiendo completar en segundos vistas con series de 30 a 300+ nodos SVG.

## [0.2.0] - 2026-10-21

### Añadido
- **Arquitectura 100% agnóstica de aplicación (`tb_audit/config.py`, `config.example.json`)**:
  - Separación completa entre el motor de auditoría y los perfiles específicos de aplicación (`config.local.json`, ignorado en git).
  - Nuevo flag `--pkg PACKAGE` en CLI para auditar cualquier paquete Android al vuelo.
  - Detección dinámica en `tb_audit/cdp.py` de bases de datos de internacionalización en `IndexedDB` dentro de WebViews híbridos.
- **Rediseño de snippets de código y tarjetas ejecutivas (`tb_audit/report.py`, `tb_audit/wcag_catalog.py`)**:
  - Limpieza automática de clases hash autogeneradas (`styled-components`), `<span>` decorativos vacíos y rutas largas de iconos en los bloques `.dombox`.
  - Formateo multi-línea con sangría de 2 espacios, resaltado de sintaxis HTML/JS y botón **`Copiar HTML`** en cada paso.
  - Opciones de remediación para desarrolladores (**Opción A** y **Opción B**) con ejemplos de código resaltados (`<pre class="code-snip">`) y píldoras `<code class="inl-code">` sin desborde horizontal.
- **Tabla opcional de regresión contra tickets Jira y auditoría de diccionario i18n en memoria (`IndexedDB`)**:
  - Cruza cada elemento DOM con la key de traducción que lo genera e identifica el origen del defecto (`Diccionario i18n` vs `Código del componente`).
- **Desatasco automático de teclado virtual en vistas con `<input>` (`talkback_audit.py`)**:
  - Detecta cuando un campo editable abre el teclado o deja a TalkBack en el anuncio secundario `«Tocar dos veces para activar»`, cierra el teclado y avanza el foco para completar el barrido lineal.
- **Documentación técnica extendida en `docs/`**:
  - `docs/architecture.md`, `docs/wcag-rules-catalog.md`, `docs/configuration-and-profiles.md` y `docs/troubleshooting-talkback-android.md`.

## [0.1.0] - 2026-10-20

### Añadido
- **Inspector técnico DOM / ARIA para WebView por Chrome DevTools Protocol (`tb_audit/cdp.py`)**: conexión automática al socket `webview_devtools_remote_<pid>` del emulador, extracción de nodos DOM (`data-testid`, `id`, `role`, `aria-label`, `aria-labelledby`, `tabindex`, `outerHTML`) y correlación con cada paso del reporte HTML (`.dombox`).

## [0.0.9] - 2026-10-20

### Añadido
- **Navegación lineal 100% automática con gestos reales de TalkBack (`--mode swipe`)**: inyección de eventos táctiles por el socket de consola QEMU del emulador (`127.0.0.1:<port>` → `event mouse`), permitiendo ejecutar `emu_swipe`, `emu_double_tap` y `emu_explore_touch` nativos de TalkBack sin intervención manual.
- **Salto inteligente de gráficas (`[auto-skip gráfica]`) y recorrido automático de carruseles (`[auto-carrusel]`)**: tras capturar los primeros 5 puntos de una gráfica (activando `TB-CHART-001`), el barrido automático salta el resto de los puntos de la serie para auditar toda la vista hasta el final (`No hay más elemento enfocable`), y activa automáticamente el avance en carruseles para auditar todas sus tarjetas.
- **Limpieza de color en `tb_ocr.swift` para la barra de subtítulos**: aplana píxeles no blancos (`RGB < 170`) en la franja del caption de TalkBack para eliminar el texto oscuro de la app que se transparenta detrás.
- **Nuevas reglas en `WCAG_CATALOG`**:
  - `TB-I18N-001` (`WCAG 3.1.2 / 2.4.6` - Internacionalización / i18n): detecta keys crudas sin resolver, textos en inglés dentro de vistas en español, variables sin interpolar (`{placeholder}`) e inconsistencias ortográficas o de voseo.
  - `TB-LINK-001` (`WCAG 2.4.4` - Propósito de los enlaces): detecta enlaces sin destino (`«(Abrir una nueva ventana). vínculo»`) y etiquetas duplicadas (`«Saber más. Saber más...»`).

## [0.0.8] - 2026-10-20

### Añadido
- **Parametrización de usuario para hooks SSO (`--user` / `-u` y `--core-user-id`)** en `talkback_audit.py` y `tb_audit/config.py`.
- **Arranque automático de emulador (`AdbClient.ensure_emulator_running` / `--avd`)**: si no hay ningún emulador activo en `adb devices`, detecta el AVD instalado, lo lanza y espera a `sys.boot_completed=1`.

## [0.0.7] - 2026-10-20

### Añadido
- **Regla `TB-CHART-001` (WCAG 2.4.1 Evitar bloques - Gráficas interactivas)**: detecta cuando TalkBack queda atrapado recorriendo `>= 5` puntos individuales consecutivos de una gráfica (`Fecha: ..., Valor: ...`).
- **Simulación de latencia de red (`--net-delay MS`)**: aplica `adb emu network delay` durante la corrida para observar todos los skeletons y anuncios `«Cargando {título}»`.
- **Filtro geométrico de precisión en `tb_audit/vision.py`**: restringe la lectura del caption a líneas alineadas al borde izquierdo debajo de la cabecera `"TalkBack"`, eliminando texto de fondo.

### Cambiado
- **Rediseño de cabecera y tarjetas de estadísticas (`tb_audit/report.py`)**: contenedor `.hdr-inner` alineado a `1180px`, metadatos en chips (`.meta-chip`) y grilla uniforme de 6 columnas (`.stats`).
- **Proporciones de tabla y filtrado del árbol accesible (`tb_audit/report.py`, `tb_audit/rules.py`)**: `<colgroup>` con anchos fijos y exclusión de contenedores de layout vacíos (`FrameLayout`, `LinearLayout`, `View` no clicable sin texto).

## [0.0.6] - 2026-10-19

### Cambiado
- **Desacoplamiento modular (`tb_audit/`)**: refactorización en un paquete estructurado por responsabilidades (`config.py`, `adb_client.py`, `sso.py`, `vision.py`, `wcag_catalog.py`, `rules.py`, `report.py`), dejando `talkback_audit.py` como entrypoint CLI ligero.
- **Preflight de entorno y modo `--self-test`**: verificación de SDK, detección temprana de `locale` del emulador (`en-US` vs `es-AR`) y autodiagnóstico sin emulador.

## [0.0.5] - 2026-10-19

### Añadido
- **Catálogo taxonómico completo WCAG 2.2 (`WCAG_PRINCIPLES`, `WCAG_GUIDELINES`, `WCAG_CRITERIA` con los 86 criterios A/AA/AAA)**.
- **Detección automática de pantallas/drawers con Skeletons (`ocr_step_info` / `TB-SKEL-001`)**: identifica vistas en estado de carga y verifica si TalkBack anunció `«Cargando {título}»` / `«Loading {title}»`.

## [0.0.4] - 2026-10-19

### Añadido
- **Resumen ejecutivo por criterio WCAG**, **filmstrip interactivo**, **buscador en tiempo real**, **visor Lightbox con teclado** y **modo de impresión PDF (`@media print`)**.

## [0.0.3] - 2026-10-19

### Añadido
- **Keep-alive de sesión en segundo plano (`--keep-alive`)**, **persistencia en `steps.json` (`--rebuild`)** y **heurísticas de secuencia (`Focus Return` y contenedores fusionados)**.

## [0.0.2] - 2026-10-19

### Añadido
- **Modo manual asistido (`--manual`)** con detección de cambio de pantalla por firma de píxeles y hooks opcionales de login.

## [0.0.1] - 2026-10-19

### Añadido
- Activación/desactivación de TalkBack y de **"Display speech output"** vía `adb`, captura única de árbol accesible (`uiautomator dump`) y extracción OCR de utterances mediante `Vision.framework` (`tb_ocr.swift`).
