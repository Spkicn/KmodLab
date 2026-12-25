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
find_usb() {
    for dev in /sys/bus/usb/devices/*-*; do
        [ -f "$dev/idVendor" ] || continue
        vendor=$(cat "$dev/idVendor" 2>/dev/null) || continue
        product=$(cat "$dev/idProduct" 2>/dev/null) || continue
        [ "$vendor:$product" = "$vidpid" ] || continue
        return 0
    done
    return 1
}
bound() {
    for link in "$dev":*/driver/module; do
        [ "$(readlink -f "$link")" = "/sys/module/$module" ] && return 0
    done
    return 1
}
wait_for_usb() {
    tries=0
    while ! find_usb; do
        tries=$((tries + 1))
        [ "$tries" -lt 150 ] || fail "USB enumeration $vidpid"
        usleep 100000
    done
    echo "KML_USB_PRESENT $vidpid"
    if [ "$require_bound" = 1 ]; then
        tries=0
        while ! bound; do
            tries=$((tries + 1))
            [ "$tries" -lt 150 ] || fail "USB binding $module"
            usleep 100000
        done
        echo KML_USB_BOUND
    fi
}
if [ -f /usb-check ]; then
    read -r vidpid module require_bound replug < /usb-check || fail usb-config
    echo KML_USB_READY
    wait_for_usb
    if [ "$replug" = 1 ]; then
        echo KML_USB_REMOVE
        tries=0
        while find_usb; do
            tries=$((tries + 1))
            [ "$tries" -lt 100 ] || fail usb-disconnect
            usleep 100000
        done
        echo KML_USB_ABSENT
        wait_for_usb
    fi
fi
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
