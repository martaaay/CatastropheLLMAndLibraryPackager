#!/bin/bash
# Builds the LocalLLM boot card system image: Ubuntu 24.04 + desktop + NVIDIA driver + Ollama +
# the chat app pre-downloaded, so a PC with an NVIDIA RTX card boots straight into the offline AI.
#
#   On Linux (as root):     sudo bash bootcard/build-image.sh
#   On a Mac (Docker):      bash bootcard/build-in-docker.sh
#   Options: --minimal (no desktop/NVIDIA/chat app; for testing)   --out DIR   --root-gb N
#
# Result: bootcard/out/LocalLLM-bootcard-<date>.img.gz (+ .json). The image holds only the system
# (boot + Linux, ~32 GB uncompressed, ~6-8 GB compressed). The library, documents, software, models
# and LocalLLM itself go on the card's big exFAT area, written by `localllm.py make-card`.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd -P)"
SRC="$(cd "$HERE/.." && pwd -P)"
MINIMAL=0; OUT="$HERE/out"; ROOT_GB=32; SUITE=noble; USERNAME=localllm
while [ $# -gt 0 ]; do case "$1" in
  --minimal) MINIMAL=1;; --out) OUT="$2"; shift;; --root-gb) ROOT_GB="$2"; shift;; *) echo "unknown option $1"; exit 2;; esac; shift; done
[ "$(id -u)" = 0 ] || { echo "Run as root (sudo), or on a Mac use bootcard/build-in-docker.sh"; exit 1; }
[ "$(uname -m)" = x86_64 ] || echo "!! Building on $(uname -m): the image is for x86-64 PCs; this works only with emulation (slow)."

need="mmdebstrap gdisk dosfstools mtools e2fsprogs zstd curl ca-certificates pigz"
missing=""; for p in $need; do dpkg -s "$p" >/dev/null 2>&1 || missing="$missing $p"; done
[ -n "$missing" ] && { echo "Installing build tools:$missing"; apt-get update -q && apt-get install -y -q $missing; }

WORK="$(mktemp -d /var/tmp/localllm-build.XXXXXX)"
trap 'rm -rf "$WORK"' EXIT
ROOTFS="$WORK/rootfs"; mkdir -p "$OUT"
STAMP="$(date +%Y%m%d)"; NAME="LocalLLM-bootcard-$STAMP$( [ $MINIMAL = 1 ] && echo -minimal)"
ROOT_UUID="$(cat /proc/sys/kernel/random/uuid)"; ESP_ID="$(printf '%08X' $((RANDOM*65536+RANDOM)))"

PKGS="linux-generic,linux-firmware,initramfs-tools,shim-signed,grub-efi-amd64-signed,grub-common,systemd-sysv,systemd-resolved,"
PKGS+="sudo,network-manager,openssh-client,curl,ca-certificates,git,bubblewrap,python3,python3-gi,gir1.2-ayatanaappindicator3-0.1,"
PKGS+="apparmor,zenity,libnotify-bin,exfatprogs,zstd,pciutils,usbutils,locales,tzdata,less,nano,rsync,gdisk,parted,libfuse2t64,ubuntu-drivers-common"
if [ $MINIMAL = 0 ]; then
  PKGS+=",ubuntu-desktop-minimal,ubuntu-session,ubuntu-settings,gnome-shell-extension-appindicator,yaru-theme-gtk,yaru-theme-icon,gnome-terminal,nautilus,fonts-noto-color-emoji,gdm3"
fi

echo "=== 1/4 Ubuntu $SUITE system (downloads ~1.5-3 GB)"
mmdebstrap --variant=minbase --components="main restricted universe multiverse" --include="$PKGS" \
  --aptopt='APT::Install-Recommends "false"' \
  --customize-hook='echo localllm-card > "$1/etc/hostname"' \
  "$SUITE" "$ROOTFS" \
  "deb http://archive.ubuntu.com/ubuntu $SUITE main restricted universe multiverse" \
  "deb http://archive.ubuntu.com/ubuntu $SUITE-updates main restricted universe multiverse" \
  "deb http://security.ubuntu.com/ubuntu $SUITE-security main restricted universe multiverse"

echo "=== 2/4 LocalLLM setup inside the image"
mount -t proc proc "$ROOTFS/proc"; mount --rbind /sys "$ROOTFS/sys"; mount --rbind /dev "$ROOTFS/dev"
cleanup_mounts() { umount -R "$ROOTFS/dev" "$ROOTFS/sys" "$ROOTFS/proc" 2>/dev/null || true; }
trap 'cleanup_mounts; rm -rf "$WORK"' EXIT
cp /etc/resolv.conf "$ROOTFS/etc/resolv.conf.build" 2>/dev/null || true
rm -f "$ROOTFS/etc/resolv.conf"; cp /etc/resolv.conf "$ROOTFS/etc/resolv.conf"
mkdir -p "$ROOTFS/usr/local/lib/localllm" "$ROOTFS/usr/local/share/localllm"
cp "$SRC/core/gpt.py" "$HERE/files/localllm-firstboot" "$ROOTFS/usr/local/lib/localllm/"
chmod 755 "$ROOTFS/usr/local/lib/localllm/localllm-firstboot"
cp "$HERE/files/localllm-firstboot.service" "$HERE/files/ollama.service" "$ROOTFS/etc/systemd/system/"
cp "$HERE/files/ollama-start" "$ROOTFS/usr/local/lib/localllm/"; chmod 755 "$ROOTFS/usr/local/lib/localllm/ollama-start"
# a snapshot of LocalLLM itself, copied to the data area on first boot if the card has none yet
python3 "$SRC/localllm.py" share "$WORK/src.zip" >/dev/null
(cd "$ROOTFS/usr/local/share/localllm" && python3 -m zipfile -e "$WORK/src.zip" . )
# Cache exactly the chat version the launcher starts; any other one can't start offline.
WEBUI_VERSION="$(cd "$SRC" && python3 -c 'from core.native_webui import VERSION; print(VERSION)')"
WEBUI_VERSION=$WEBUI_VERSION MINIMAL=$MINIMAL USERNAME=$USERNAME chroot "$ROOTFS" /bin/bash -e <<'CHROOT'
export DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8
locale-gen en_US.UTF-8 >/dev/null; update-locale LANG=en_US.UTF-8
useradd -m -u 1000 -s /bin/bash -G sudo,adm,plugdev,dialout,video,render "$USERNAME" 2>/dev/null || true
echo "$USERNAME:localllm" | chpasswd   # password "localllm" (signs in automatically; change it with: passwd)
echo "$USERNAME ALL=(ALL) NOPASSWD: ALL" > /etc/sudoers.d/localllm; chmod 440 /etc/sudoers.d/localllm
cat >> /etc/environment <<E
LOCALLLM_STATE=/home/$USERNAME/.localllm
LOCALLLM_MODELS=/media/LOCALLLM/models
LOCALLLM_OPEN_CHAT_ON_START=1
OLLAMA_MODELS=/media/LOCALLLM/models
E
mkdir -p /media/LOCALLLM
systemctl enable localllm-firstboot.service NetworkManager >/dev/null 2>&1 || true
if [ "$MINIMAL" = 0 ]; then
  # Ollama (runs as the user so it can use the exFAT data area)
  curl -fsSL -o /tmp/ollama.tgz https://ollama.com/download/ollama-linux-amd64.tgz
  tar -C /usr/local -xzf /tmp/ollama.tgz && rm /tmp/ollama.tgz
  systemctl enable ollama.service >/dev/null 2>&1
  # kiwix-serve (library server)
  T=$(curl -fsL https://download.kiwix.org/release/kiwix-tools/ | grep -oE 'kiwix-tools_linux-x86_64-[0-9][0-9.\-]*\.tar\.gz' | sort -uV | tail -1)
  curl -fsL "https://download.kiwix.org/release/kiwix-tools/$T" | tar -xz -C /tmp && cp /tmp/kiwix-tools_linux-x86_64*/kiwix-* /usr/local/bin/
fi
# AppArmor: allow bubblewrap (AI sandbox) to create its namespaces
mkdir -p /etc/apparmor.d
cat > /etc/apparmor.d/localllm-bwrap <<'A'
abi <abi/4.0>,
include <tunables/global>
profile localllm-bwrap /usr/bin/bwrap flags=(unconfined) {
  userns,
}
A
if [ "$MINIMAL" = 0 ]; then
  # NVIDIA: newest signed open kernel modules for the generic kernel (RTX 20-series and newer)
  apt-get update -q
  V=$(apt-cache search --names-only '^linux-modules-nvidia-[0-9]+-open-generic$' | grep -oE '[0-9]+' | sort -n | tail -1)
  [ -n "$V" ] && apt-get install -y -q --no-install-recommends "linux-modules-nvidia-$V-open-generic" "nvidia-driver-$V-open" nvidia-utils-$V || echo "!! NVIDIA driver not installed"
  # Firefox from Mozilla (Ubuntu's own is a snap, which can't be preinstalled this way)
  install -d -m 0755 /etc/apt/keyrings
  curl -fsSL https://packages.mozilla.org/apt/repo-signing-key.gpg -o /etc/apt/keyrings/packages.mozilla.org.asc
  echo "deb [signed-by=/etc/apt/keyrings/packages.mozilla.org.asc] https://packages.mozilla.org/apt mozilla main" > /etc/apt/sources.list.d/mozilla.list
  printf 'Package: *\nPin: origin packages.mozilla.org\nPin-Priority: 1000\n' > /etc/apt/preferences.d/mozilla
  apt-get update -q && apt-get install -y -q firefox
  # sign in automatically
  mkdir -p /etc/gdm3; printf '[daemon]\nAutomaticLoginEnable=true\nAutomaticLogin=%s\n' "$USERNAME" > /etc/gdm3/custom.conf
  # per-user tools, pre-downloaded so everything works offline: uv, Python 3.11, the chat app, OpenCode
  runuser -u "$USERNAME" -- env WEBUI_VERSION="$WEBUI_VERSION" bash -lc '
    curl -LsSf https://astral.sh/uv/install.sh | sh >/dev/null
    ~/.local/bin/uv python install 3.11
    ~/.local/bin/uvx --python 3.11 --from "open-webui==$WEBUI_VERSION" python -I -c "import importlib.metadata as m; m.version(\"open-webui\")" >/dev/null 2>&1 && echo "chat app cached"
    curl -fsSL https://opencode.ai/install | bash >/dev/null 2>&1 && echo "OpenCode installed" || true'
fi
mkdir -p "/home/$USERNAME/.config/autostart"
cat > "/home/$USERNAME/.config/autostart/localllm-tray.desktop" <<D
[Desktop Entry]
Type=Application
Name=Offline LLM + Data
Exec=/usr/bin/python3 /media/LOCALLLM/LocalLLM/menubar/linux_tray.py
X-GNOME-Autostart-Delay=3
D
chown -R 1000:1000 "/home/$USERNAME"
# fstab: system, boot partition, and the data area (by label; boots fine without it)
apt-get clean; rm -rf /var/lib/apt/lists/* /tmp/*
CHROOT
cat > "$ROOTFS/etc/fstab" <<F
UUID=$ROOT_UUID  /           ext4   defaults,noatime,errors=remount-ro  0 1
UUID=${ESP_ID:0:4}-${ESP_ID:4:4}  /boot/efi   vfat   umask=0077,nofail  0 1
LABEL=LOCALLLM   /media/LOCALLLM  exfat  uid=1000,gid=1000,fmask=0022,dmask=0022,nofail,x-systemd.device-timeout=10s  0 0
LABEL=localllm-work  /home        ext4   defaults,noatime,nofail,x-systemd.device-timeout=10s  0 2
F
mkdir -p "$ROOTFS/boot/efi"
mkdir -p "$ROOTFS/boot/grub"
cat > "$ROOTFS/boot/grub/grub.cfg" <<G
set timeout=3
menuentry "LocalLLM (Ubuntu)" { search --no-floppy --fs-uuid --set=root $ROOT_UUID; linux /boot/vmlinuz root=UUID=$ROOT_UUID ro quiet splash nvidia-drm.modeset=1 console=ttyS0,115200 console=tty0; initrd /boot/initrd.img }
menuentry "LocalLLM (safe graphics)" { search --no-floppy --fs-uuid --set=root $ROOT_UUID; linux /boot/vmlinuz root=UUID=$ROOT_UUID ro nomodeset console=ttyS0,115200 console=tty0; initrd /boot/initrd.img }
G
cleanup_mounts
rm -f "$ROOTFS/etc/resolv.conf"; ln -s ../run/systemd/resolve/stub-resolv.conf "$ROOTFS/etc/resolv.conf"

echo "=== 3/4 Boot partition (UEFI, Secure Boot capable via Ubuntu's signed shim)"
ESP="$WORK/esp.img"; rm -f "$ESP"; mkfs.vfat -F 32 -n LLMBOOT -i "$ESP_ID" -C "$ESP" $((512*1024)) >/dev/null
STUB="search --no-floppy --fs-uuid --set=root $ROOT_UUID
set prefix=(\$root)/boot/grub
configfile \$prefix/grub.cfg"
printf '%s\n' "$STUB" > "$WORK/stub.cfg"
mmd -i "$ESP" ::/EFI ::/EFI/BOOT ::/EFI/ubuntu
mcopy -i "$ESP" "$ROOTFS/usr/lib/shim/shimx64.efi.signed.latest" ::/EFI/BOOT/BOOTX64.EFI 2>/dev/null || mcopy -i "$ESP" "$ROOTFS/usr/lib/shim/shimx64.efi.signed" ::/EFI/BOOT/BOOTX64.EFI
mcopy -i "$ESP" "$ROOTFS/usr/lib/grub/x86_64-efi-signed/grubx64.efi.signed" ::/EFI/BOOT/grubx64.efi
mcopy -i "$ESP" "$ROOTFS/usr/lib/shim/mmx64.efi" ::/EFI/BOOT/mmx64.efi 2>/dev/null || true
mcopy -i "$ESP" "$WORK/stub.cfg" ::/EFI/BOOT/grub.cfg
mcopy -i "$ESP" "$WORK/stub.cfg" ::/EFI/ubuntu/grub.cfg

echo "=== 4/4 Disk image"
ROOTIMG="$WORK/root.img"
mkfs.ext4 -q -F -L localllm-root -U "$ROOT_UUID" -d "$ROOTFS" "$ROOTIMG" "${ROOT_GB}G"
IMG="$WORK/$NAME.img"
ESP_SECT=$((512*1024*2)); ROOT_SECT=$((ROOT_GB*1024*1024*2))
TOTAL=$((2048 + ESP_SECT + ROOT_SECT + 2048 + 34))
truncate -s $((TOTAL*512)) "$IMG"
sgdisk -o -n 1:2048:+${ESP_SECT} -t 1:ef00 -c 1:LLMBOOT -n 2:$((2048+ESP_SECT)):+${ROOT_SECT} -t 2:8304 -c 2:localllm-root "$IMG" >/dev/null
sgdisk -v "$IMG" | grep -q "No problems found" || { echo "!! partition table check failed"; exit 1; }
dd if="$ESP" of="$IMG" bs=1M seek=1 conv=notrunc,sparse status=none
dd if="$ROOTIMG" of="$IMG" bs=1M seek=$((1 + 512)) conv=notrunc,sparse status=none
echo "Compressing..."
pigz -c "$IMG" > "$OUT/$NAME.img.gz"
python3 - "$OUT/$NAME.img.gz" "$IMG" "$MINIMAL" <<'PY'
import json, os, sys, hashlib
gz, img, minimal = sys.argv[1], sys.argv[2], sys.argv[3] == "1"
h = hashlib.sha256(open(gz, "rb").read()).hexdigest()
json.dump({"image": os.path.basename(gz), "bytes": os.path.getsize(img), "sha256_gz": h, "minimal": minimal,
           "built": __import__("time").strftime("%Y-%m-%d")}, open(gz[:-len(".img.gz")] + ".json", "w"), indent=1)
PY
ls -lh "$OUT/$NAME".*
echo "Done. Write it to a card with:  bash make-card.sh   (or the control panel: Setup > Boot card)"
