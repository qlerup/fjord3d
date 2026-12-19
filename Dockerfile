# syntax=docker/dockerfile:1
# The Ubuntu 22.04 AppImage needs the TIFF 5 ABI, while Bookworm ships TIFF 6.
FROM ubuntu:22.04 AS studio-libs
RUN apt-get update && apt-get install -y --no-install-recommends libtiff5 libjpeg-turbo8 \
    && mkdir /studio-libs \
    && cp -L /usr/lib/*/libtiff.so.5 /usr/lib/*/libjpeg.so.8 /studio-libs/

FROM debian:bookworm-slim AS studio-memory
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev libjemalloc-dev
COPY native/studio_scratch.c /src/
RUN gcc -std=c11 -O2 -Wall -Wextra -Werror -fPIC -shared -Wl,-z,defs,-z,relro,-z,now \
    /src/studio_scratch.c -ljemalloc -o /studio_scratch.so

FROM python:3.11-slim-bookworm AS studio-base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    TZ=Europe/Copenhagen

ARG TUS_JS_VERSION=4.2.3
ARG BAMBUSTUDIO_APPIMAGE_URL=https://github.com/bambulab/BambuStudio/releases/download/v02.09.02.65/BambuStudio_ubuntu22.04-v02.09.02.65-20261208150728.AppImage
ARG BAMBUSTUDIO_RELEASES_API=https://api.github.com/repos/bambulab/BambuStudio/releases/latest
ARG BAMBUSTUDIO_STRICT_LIB_CHECK=1

WORKDIR /app
COPY --from=studio-libs /studio-libs/ /opt/bambu-studio/libs/

RUN set -eux; \
    export DEBIAN_FRONTEND=noninteractive; \
    apt-get update; \
    apt-get upgrade -y; \
    apt-get install -y --no-install-recommends \
        curl \
        ca-certificates \
        fonts-dejavu-core \
        tzdata \
        libasound2 \
        libdbus-1-3 \
        libdrm2 \
        libegl1 \
        libegl-mesa0 \
        libfontconfig1 \
        libfreetype6 \
        libgbm1 \
        libglib2.0-0 \
        libgstreamer-plugins-base1.0-0 \
        libgstreamer1.0-0 \
        libglu1-mesa \
        libgtk-3-0 \
        libgl1-mesa-dri \
        libosmesa6 \
        libpangoft2-1.0-0 \
        libgl1 \
        libharfbuzz0b \
        libice6 \
        libjemalloc2 \
        libnss3 \
        libopengl0 \
        libpulse0 \
        libsm6 \
        libwayland-client0 \
        libwayland-cursor0 \
        libwayland-egl1 \
        libx11-6 \
        libx11-xcb1 \
        libxcb-cursor0 \
        libxcb-icccm4 \
        libxcb-image0 \
        libxcb-keysyms1 \
        libxcb-randr0 \
        libxcb-render-util0 \
        libxcb-shape0 \
        libxcb-shm0 \
        libxcb-sync1 \
        libxcb-xfixes0 \
        libxcb-xinerama0 \
        libxcb-xkb1 \
        libxcb1 \
        libxcomposite1 \
        libxcursor1 \
        libxdamage1 \
        libxext6 \
        libxfixes3 \
        libxi6 \
        libxinerama1 \
        libxkbcommon-x11-0 \
        libxkbcommon0 \
        libxrandr2 \
        libxrender1 \
        xvfb \
        xauth; \
    pick_first_available() { \
        for pkg in "$@"; do \
            candidate="$(apt-cache policy "$pkg" 2>/dev/null | awk '/Candidate:/ {print $2; exit}')"; \
            if [ -n "$candidate" ] && [ "$candidate" != "(none)" ] && apt-cache show "$pkg" >/dev/null 2>&1; then \
                printf '%s' "$pkg"; \
                return 0; \
            fi; \
        done; \
        return 1; \
    }; \
    has_file_match() { \
        for pattern in "$@"; do \
            for f in $pattern; do \
                if [ -e "$f" ]; then \
                    return 0; \
                fi; \
            done; \
        done; \
        return 1; \
    }; \
    js40_pkg="$(pick_first_available libjavascriptcoregtk-4.0-18t64 libjavascriptcoregtk-4.0-18 || true)"; \
    wk40_pkg="$(pick_first_available libwebkit2gtk-4.0-37t64 libwebkit2gtk-4.0-37 || true)"; \
    js41_pkg="$(pick_first_available libjavascriptcoregtk-4.1-0t64 libjavascriptcoregtk-4.1-0 || true)"; \
    wk41_pkg="$(pick_first_available libwebkit2gtk-4.1-0t64 libwebkit2gtk-4.1-0 || true)"; \
    js60_pkg="$(pick_first_available libjavascriptcoregtk-6.0-1t64 libjavascriptcoregtk-6.0-1 || true)"; \
    wk60_pkg="$(pick_first_available libwebkitgtk-6.0-4t64 libwebkitgtk-6.0-4 || true)"; \
    runtime_wk_major=""; \
    runtime_js_major=""; \
    runtime_js_pkg=""; \
    runtime_wk_pkg=""; \
    if [ -n "$wk41_pkg" ]; then \
        runtime_wk_major="4.1"; \
        runtime_wk_pkg="$wk41_pkg"; \
    elif [ -n "$wk60_pkg" ]; then \
        runtime_wk_major="6.0"; \
        runtime_wk_pkg="$wk60_pkg"; \
    elif [ -n "$wk40_pkg" ]; then \
        runtime_wk_major="4.0"; \
        runtime_wk_pkg="$wk40_pkg"; \
    else \
        echo "Fejl: Ingen kompatibel WebKit runtime fundet i apt repo." >&2; \
        exit 1; \
    fi; \
    if [ "$runtime_wk_major" = "4.1" ] && [ -n "$js41_pkg" ]; then \
        runtime_js_major="4.1"; \
        runtime_js_pkg="$js41_pkg"; \
    elif [ "$runtime_wk_major" = "6.0" ] && [ -n "$js60_pkg" ]; then \
        runtime_js_major="6.0"; \
        runtime_js_pkg="$js60_pkg"; \
    elif [ -n "$js41_pkg" ]; then \
        runtime_js_major="4.1"; \
        runtime_js_pkg="$js41_pkg"; \
    elif [ -n "$js60_pkg" ]; then \
        runtime_js_major="6.0"; \
        runtime_js_pkg="$js60_pkg"; \
    elif [ -n "$js40_pkg" ]; then \
        runtime_js_major="4.0"; \
        runtime_js_pkg="$js40_pkg"; \
    else \
        echo "Fejl: Ingen kompatibel JavaScriptCore runtime fundet i apt repo." >&2; \
        exit 1; \
    fi; \
    if [ "$runtime_wk_major" = "4.0" ]; then \
        runtime_soup_pkg="$(pick_first_available libsoup2.4-1t64 libsoup2.4-1 || true)"; \
    else \
        runtime_soup_pkg="$(pick_first_available libsoup-3.0-0t64 libsoup-3.0-0 || true)"; \
    fi; \
    if [ -z "$runtime_soup_pkg" ]; then \
        echo "Fejl: Kunne ikke finde passende libsoup runtime for WebKit $runtime_wk_major" >&2; \
        exit 1; \
    fi; \
    echo "Bambu runtime libs: webkit=$runtime_wk_major jsc=$runtime_js_major soup=$runtime_soup_pkg"; \
    apt-get install -y --no-install-recommends "$runtime_js_pkg" "$runtime_wk_pkg" "$runtime_soup_pkg"; \
    ldconfig; \
    if [ "$runtime_js_major" = "4.1" ]; then \
        js_src_glob='/usr/lib/*/libjavascriptcoregtk-4.1.so.0'; \
    elif [ "$runtime_js_major" = "6.0" ]; then \
        js_src_glob='/usr/lib/*/libjavascriptcoregtk-6.0.so.1'; \
    else \
        js_src_glob=''; \
    fi; \
    if [ "$runtime_wk_major" = "4.1" ]; then \
        wk_src_glob='/usr/lib/*/libwebkit2gtk-4.1.so.0'; \
    elif [ "$runtime_wk_major" = "6.0" ]; then \
        wk_src_glob='/usr/lib/*/libwebkitgtk-6.0.so.4'; \
    else \
        wk_src_glob=''; \
    fi; \
    if [ "$runtime_js_major" != "4.0" ]; then \
        if ! ldconfig -p | grep -q 'libjavascriptcoregtk-4.0.so.18'; then \
            for src in $js_src_glob; do \
                if [ -f "$src" ]; then \
                    ln -sf "$src" "$(dirname "$src")/libjavascriptcoregtk-4.0.so.18"; \
                    break; \
                fi; \
            done; \
        fi; \
    fi; \
    if [ "$runtime_wk_major" != "4.0" ]; then \
        if ! ldconfig -p | grep -q 'libwebkit2gtk-4.0.so.37'; then \
            for src in $wk_src_glob; do \
                if [ -f "$src" ]; then \
                    ln -sf "$src" "$(dirname "$src")/libwebkit2gtk-4.0.so.37"; \
                    break; \
                fi; \
            done; \
        fi; \
        ldconfig; \
    fi; \
    if ! ldconfig -p | grep -q 'libjavascriptcoregtk-4.0.so.18' && ! has_file_match /usr/lib/*/libjavascriptcoregtk-4.0.so.18 /usr/local/lib/libjavascriptcoregtk-4.0.so.18; then \
        echo "Fejl: Mangler libjavascriptcoregtk-4.0.so.18 efter runtime setup." >&2; \
        exit 1; \
    fi; \
    if ! ldconfig -p | grep -q 'libwebkit2gtk-4.0.so.37' && ! has_file_match /usr/lib/*/libwebkit2gtk-4.0.so.37 /usr/local/lib/libwebkit2gtk-4.0.so.37; then \
        echo "Fejl: Mangler libwebkit2gtk-4.0.so.37 efter runtime setup." >&2; \
        exit 1; \
    fi; \
    ldconfig; \
    mkdir -p /opt/bambu-studio; \
    appimage_url="${BAMBUSTUDIO_APPIMAGE_URL}"; \
    if [ -z "$appimage_url" ]; then \
        arch="$(dpkg --print-architecture)"; \
        release_json="$(curl -fsSL "${BAMBUSTUDIO_RELEASES_API}")"; \
        asset_urls="$(printf '%s' "$release_json" | grep -oE 'https://[^\"]+\.AppImage' | tr -d '\r' || true)"; \
        if [ "$arch" = "amd64" ]; then \
            appimage_url="$(printf '%s\n' "$asset_urls" | grep -Ei '(amd64|x86_64|linux_ubuntu|linux_fedora)' | head -n1 || true)"; \
        elif [ "$arch" = "arm64" ]; then \
            appimage_url="$(printf '%s\n' "$asset_urls" | grep -Ei '(arm64|aarch64)' | head -n1 || true)"; \
        fi; \
        if [ -z "$appimage_url" ]; then \
            appimage_url="$(printf '%s\n' "$asset_urls" | head -n1 || true)"; \
        fi; \
    fi; \
    appimage_url="$(printf '%s' "$appimage_url" | tr -d '\r\n')"; \
    if [ -z "$appimage_url" ]; then \
        echo "Kunne ikke finde BambuStudio AppImage URL. Sæt BAMBUSTUDIO_APPIMAGE_URL som build-arg." >&2; \
        exit 1; \
    fi; \
    curl -fL "$appimage_url" -o /opt/bambu-studio/BambuStudio.AppImage; \
    if [ "$(basename "$appimage_url")" = "BambuStudio_ubuntu22.04-v02.09.02.65-20261208150728.AppImage" ]; then \
        echo "324c25c83256177ef917cc7aeaccab564e9b669aa74d232973affdc7ee8ef099  /opt/bambu-studio/BambuStudio.AppImage" | sha256sum -c -; \
    fi; \
    chmod +x /opt/bambu-studio/BambuStudio.AppImage; \
    cd /opt/bambu-studio; \
    ./BambuStudio.AppImage --appimage-extract >/dev/null; \
    mv squashfs-root appdir; \
    find appdir -type d -exec chmod 755 {} +; \
    find /opt/bambu-studio/appdir -type f \( -name package.json -o -name package-lock.json -o -name npm-shrinkwrap.json -o -name yarn.lock -o -name pnpm-lock.yaml \) -delete; \
    cp /opt/bambu-studio/libs/*.so.* /opt/bambu-studio/appdir/bin/; \
    check_targets=""; \
    if [ -f /opt/bambu-studio/appdir/AppRun ]; then \
        check_targets="$check_targets /opt/bambu-studio/appdir/AppRun"; \
    fi; \
    if [ -f /opt/bambu-studio/appdir/bin/bambu-studio-console ]; then \
        check_targets="$check_targets /opt/bambu-studio/appdir/bin/bambu-studio-console"; \
    fi; \
    if [ -f /opt/bambu-studio/appdir/bin/bambu-studio ]; then \
        check_targets="$check_targets /opt/bambu-studio/appdir/bin/bambu-studio"; \
    fi; \
    missing_libs=""; \
    if [ -n "$check_targets" ]; then \
        missing_libs="$(for target in $check_targets; do LD_LIBRARY_PATH="/opt/bambu-studio/appdir/bin${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" ldd "$target" 2>/dev/null | awk '/not found/{print $1}'; done | sort -u)"; \
    fi; \
    if [ -n "$missing_libs" ]; then \
        echo "BambuStudio core-binary mangler delte biblioteker:" >&2; \
        echo "$missing_libs" >&2; \
        if [ "${BAMBUSTUDIO_STRICT_LIB_CHECK}" = "1" ]; then \
            exit 1; \
        fi; \
    fi; \
    ln -sf /opt/bambu-studio/appdir/AppRun /usr/local/bin/bambu-studio-apprun; \
    if [ -f /opt/bambu-studio/appdir/bin/bambu-studio-console ]; then \
        ln -sf /opt/bambu-studio/appdir/bin/bambu-studio-console /usr/local/bin/bambu-studio-console-raw; \
    fi; \
    printf '%s\n' \
        '#!/bin/sh' \
        'set -eu' \
        'export HOME="${HOME:-/tmp}"' \
        'export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/tmp/runtime-bambu}"' \
        'mkdir -p "$XDG_RUNTIME_DIR"' \
        'chmod 700 "$XDG_RUNTIME_DIR" 2>/dev/null || true' \
        'export LIBGL_ALWAYS_SOFTWARE="${LIBGL_ALWAYS_SOFTWARE:-1}"' \
        'export QT_X11_NO_MITSHM="${QT_X11_NO_MITSHM:-1}"' \
        'export GDK_BACKEND="${GDK_BACKEND:-x11}"' \
        'export NO_AT_BRIDGE="${NO_AT_BRIDGE:-1}"' \
        'run_bambu() {' \
        '    target="$1"' \
        '    shift' \
        '    if [ -n "${FJORD3D_SLICE_SCRATCH:-}" ]; then' \
        '        set -- env LD_PRELOAD=libjemalloc.so.2:/usr/local/lib/studio_scratch.so MALLOC_CONF=narenas:1,oversize_threshold:0,retain:true,dirty_decay_ms:0,muzzy_decay_ms:0 "$target" "$@"' \
        '    else' \
        '        set -- "$target" "$@"' \
        '    fi' \
        '    if command -v xvfb-run >/dev/null 2>&1; then' \
        '        xvfb-run -a -s "-screen 0 1280x1024x24 +extension GLX +render" "$@"' \
        '    else' \
        '        "$@"' \
        '    fi' \
        '}' \
        'primary="/opt/bambu-studio/appdir/bin/bambu-studio-console"' \
        'secondary="/opt/bambu-studio/appdir/AppRun"' \
        'if [ ! -x "$primary" ]; then primary="$secondary"; secondary=""; fi' \
        'set +e' \
        'run_bambu "$primary" "$@"' \
        'code="$?"' \
        'set -e' \
        'case "$code" in 134|136|139)' \
        '    if [ -n "$secondary" ] && [ -x "$secondary" ]; then' \
        '        run_bambu "$secondary" "$@"' \
        '        exit "$?"' \
        '    fi' \
        '    ;;' \
        'esac' \
        'exit "$code"' \
        > /usr/local/bin/bambu-studio-cli; \
    chmod +x /usr/local/bin/bambu-studio-cli; \
    ln -sf /usr/local/bin/bambu-studio-cli /usr/local/bin/bambu-studio; \
    ln -sf /usr/local/bin/bambu-studio-cli /usr/local/bin/BambuStudio; \
    ln -sf /usr/local/bin/bambu-studio-cli /usr/local/bin/bambu-studio-console; \
    ln -sf /usr/local/bin/bambu-studio-cli /usr/local/bin/BambuStudio-console; \
    rm -f /opt/bambu-studio/BambuStudio.AppImage; \
    apt-get purge -y --autoremove curl; \
    rm -rf /var/lib/apt/lists/*

FROM studio-base AS web
# Use the existing WebKitGTK and Xvfb runtime to capture the first WebGL frame offline.
RUN apt-get update && apt-get install -y --no-install-recommends python3-gi gir1.2-webkit2-4.1 \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install -U pip setuptools wheel \
    && pip install -r requirements.txt

COPY --from=studio-memory /studio_scratch.so /usr/local/lib/studio_scratch.so
COPY . .

RUN mkdir -p /app/static/vendor \
    && python3 -c "import urllib.request; urllib.request.urlretrieve('https://cdn.jsdelivr.net/npm/tus-js-client@${TUS_JS_VERSION}/dist/tus.min.js', '/app/static/vendor/tus.min.js')"

# Serve one pinned copy of Three.js and its controls even on offline LAN clients.
RUN python3 -c "import urllib.request; urllib.request.urlretrieve('https://registry.npmjs.org/three/-/three-0.166.1.tgz', '/tmp/three.tgz')" \
    && echo "ce585bcc9ce8a33c82b98472cc4ec2e7dae9c6a0435e38eaf0d2874a8d09bd1f  /tmp/three.tgz" | sha256sum -c - \
    && mkdir -p static/vendor/three \
    && tar -xzf /tmp/three.tgz --strip-components=1 -C static/vendor/three \
        package/LICENSE package/build/three.module.min.js \
        package/examples/jsm/controls/OrbitControls.js \
        package/examples/jsm/loaders/GLTFLoader.js package/examples/jsm/utils/BufferGeometryUtils.js \
        package/examples/jsm/loaders/STLLoader.js package/examples/jsm/loaders/OBJLoader.js \
    && sed -i "s|from 'three'|from '../../../build/three.module.min.js'|g" static/vendor/three/examples/jsm/*/*.js \
    && rm /tmp/three.tgz

RUN groupadd --gid 1001 fjord3d \
    && useradd --uid 1001 --gid fjord3d --shell /bin/sh --no-create-home fjord3d \
    && chown -R fjord3d:fjord3d /app

USER fjord3d
ENV XDG_CACHE_HOME=/tmp/fjord3d-cache MPLCONFIGDIR=/tmp/fjord3d-matplotlib
RUN bambu-studio-cli --help >/dev/null

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \
    CMD python3 -c "import urllib.request, sys; urllib.request.urlopen('http://localhost:8080/api/health')" || exit 1

CMD ["gunicorn", "--workers", "1", "--worker-class", "gthread", "--threads", "8", "--timeout", "120", "--graceful-timeout", "30", "--keep-alive", "5", "--max-requests", "0", "--max-requests-jitter", "0", "--access-logfile", "-", "--error-logfile", "-", "--log-level", "info", "--bind", "0.0.0.0:8080", "wsgi:application"]
