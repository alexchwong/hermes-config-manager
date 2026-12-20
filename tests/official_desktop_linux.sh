#!/bin/sh
# Exercise a verified official package on the disposable Ubuntu Actions runner.
set -eu

fixture=$1
target=$2
observer="$fixture/hcm-desktop-observer.log"
test -n "${HERMES_DASHBOARD_SESSION_TOKEN:-}"
test -f "$observer"
test "$target" -gt 1
scratch=$(mktemp -d "$fixture/hcm-desktop.XXXXXXXX")
chmod 700 "$scratch"
cd "$scratch"
mkdir -m 700 profile
chmod 500 "$fixture/Hermes.AppImage"
"$fixture/Hermes.AppImage" --appimage-extract > extract.log
test -x squashfs-root/AppRun
test -d squashfs-root/resources/agent-payload

display_number=${DISPLAY#:}
display_number=${display_number%%.*}
case "$display_number" in
    ""|*[!0-9]*) exit 1 ;;
esac
display_socket="/tmp/.X11-unix/X$display_number"
test -S "$display_socket"
test -f "$XAUTHORITY"

# The new network namespace has only the reviewed gateway and the test observer.
# The desktop gets a fresh home and the official frontend files. Mask the
# bundled Agent tree so a fallback cannot execute from these package bytes.
sudo --preserve-env=HERMES_DASHBOARD_SESSION_TOKEN \
  nsenter --target "$target" --net -- runuser -u "$(id -un)" --preserve-environment -- \
  bash -c '
    export HERMES_DESKTOP_REMOTE_TOKEN="$HERMES_DASHBOARD_SESSION_TOKEN"
    unset HERMES_DASHBOARD_SESSION_TOKEN
    exec bwrap --unshare-all --share-net --die-with-parent --new-session --cap-drop ALL \
      --ro-bind /usr /usr --tmpfs /usr/local --symlink usr/bin /bin \
      --symlink usr/lib /lib --symlink usr/lib64 /lib64 --proc /proc --dev /dev \
      --tmpfs /dev/shm --tmpfs /tmp --ro-bind /etc/fonts /etc/fonts \
      --ro-bind "$1/squashfs-root" /client --tmpfs /client/resources/agent-payload \
      --bind "$1/profile" /profile --ro-bind "$2" /profile/auth \
      --ro-bind "$3" "$3" --chdir /client \
      --setenv DISPLAY "$4" --setenv XAUTHORITY /profile/auth \
      --setenv HOME /profile --setenv XDG_CONFIG_HOME /profile/config \
      --setenv XDG_CACHE_HOME /profile/cache --setenv XDG_DATA_HOME /profile/data \
      --setenv HERMES_DESKTOP_USER_DATA_DIR /profile/desktop \
      --setenv HERMES_DESKTOP_REMOTE_URL http://127.0.0.1:19121 \
      /client/AppRun --no-sandbox --disable-gpu
  ' bash "$scratch" "$XAUTHORITY" "$display_socket" "$DISPLAY" > desktop.log 2>&1 &
launcher=$!
trap 'kill "$launcher" 2>/dev/null || true' EXIT

attempt=0
while test "$attempt" -lt 90; do
  if grep -Fxq "PASS packaged Desktop opened its authenticated session on the pinned gateway." "$observer"; then
    cat "$observer"
    exit 0
  fi
  if ! kill -0 "$launcher" 2>/dev/null; then
    echo "The official Desktop exited before connecting to the pinned gateway." >&2
    exit 1
  fi
  sleep 1
  attempt=$((attempt + 1))
done
echo "No authenticated session was observed from the official Desktop." >&2
exit 1
