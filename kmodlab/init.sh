#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
# Run only inside the QEMU guest's initramfs.
export PATH=/bin
/bin/busybox --install -s /bin
fail() {
    echo "KML_FAIL $1"
    poweroff -f
    exit 1
}
mount -t proc proc /proc || fail proc
mount -t sysfs sysfs /sys || fail sys
echo "KML_KERNEL $(uname -r)"
while read -r mod; do
    insmod "/$mod.ko" || fail "$mod"
    grep "^$mod " /proc/modules || fail "$mod"
    echo "KML_LOADED $mod"
done < /load-order
while read -r path; do
    test -e "$path" || fail "$path"
    echo "KML_EXISTS $path"
done < /checks
if read -r iface < /interface; then
    ip link set dev "$iface" up || fail link-up
    ip link show dev "$iface" || fail link-show
    flags=$(cat "/sys/class/net/$iface/flags") || fail flags
    [ "$((flags & 1))" = 1 ] || fail IFF_UP
    ip link set dev "$iface" down || fail link-down
    flags=$(cat "/sys/class/net/$iface/flags") || fail flags
    [ "$((flags & 1))" = 0 ] || fail IFF_DOWN
    echo "KML_LINK_CYCLE $iface"
fi
echo KML_CHECKS_DONE
poweroff -f
