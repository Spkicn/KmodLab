#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
# Run only inside the QEMU guest's initramfs.
export PATH=/bin
/bin/busybox --install -s /bin
# usbmon output is metadata only. Reaching the record cap is not truncation;
# overflow is recorded only when another valid event arrives after the cap.
trace_limit=8192
stop_trace() {
    [ -n "$tracer" ] || return 0
    kill "$tracer" 2>/dev/null || true
    wait "$tracer" 2>/dev/null || true
    tracer=
    count=$(wc -l < /transfers)
    count=${count##* }
    overflow=0
    [ ! -f /trace-overflow ] || overflow=1
    # Frame the one-shot output so the host can detect missing serial bytes.
    echo "KML_TRACE_BEGIN $count $trace_limit $overflow"
    cat /transfers
    echo "KML_TRACE_END $count $trace_limit $overflow"
}
fail() {
    if [ -n "$supplicant" ]; then kill "$supplicant" 2>/dev/null; fi
    if [ -n "$active_station" ]; then
        timeout 2 iw dev "$active_station" disconnect >/dev/null 2>&1
        timeout 2 ip link set "$active_station" down >/dev/null 2>&1
    fi
    stop_trace
    echo "KML_FAIL $1"
    poweroff -f
    exit 1
}
mount -t proc proc /proc || fail proc
mount -t sysfs sysfs /sys || fail sys
mount -t devtmpfs devtmpfs /dev || fail devtmpfs
echo "KML_KERNEL $(uname -r)"
if [ -f /firmware-checks ]; then
    while read -r digest name; do
        actual=$(sha256sum "/lib/firmware/$name") || fail "firmware unreadable $name"
        [ "${actual%% *}" = "$digest" ] || fail "firmware checksum $name"
        echo "KML_FIRMWARE_OK $name"
    done < /firmware-checks
fi
if [ -f /trace-usb ] || [ -f /scan-leaks ]; then
    mount -t debugfs nodev /sys/kernel/debug || fail debugfs
fi
if [ -f /scan-leaks ]; then
    leak=/sys/kernel/debug/kmemleak
    [ -w "$leak" ] || fail kmemleak-unavailable
    echo clear > "$leak" || fail kmemleak-clear
    echo KML_KMEMLEAK_READY
fi
load_module() {
    local target entry name actual
    target="$1"
    shift
    if [ "$target" != "$parameter_target" ]; then
        insmod "/$target.ko" || fail "$target"
        return
    fi
    while read -r entry; do
        set -- "$@" "$entry"
    done < /parameters
    insmod "/$target.ko" "$@" || fail "$target"
    for entry in "$@"; do
        name=${entry%%=*}
        actual=$(cat "/sys/module/$target/parameters/$name") || fail "parameter unreadable $name"
        [ "$name=$actual" = "$entry" ] || fail "parameter mismatch $name"
        echo "KML_PARAM_OK $entry"
    done
}
parameter_target=
if [ -f /parameter-target ]; then
    read -r parameter_target < /parameter-target || fail parameter-config
fi
while read -r mod; do
    load_module "$mod"
    grep "^$mod " /proc/modules || fail "$mod"
    echo "KML_LOADED $mod"
done < /load-order
if [ -f /debug-module ]; then
    read -r target < /debug-module || fail debug-config
    for section in .text .data .rodata .bss .text.unlikely .text.hot .data..read_mostly; do
        location="/sys/module/$target/sections/$section"
        [ -f "$location" ] || continue
        echo "KML_SECTION $section $(cat "$location")"
    done
    echo KML_DEBUG_READY
    read -r resume || fail debug-input
    [ "$resume" = go ] || fail debug-resume
fi
if [ -f /trace-usb ]; then
    [ -r /sys/kernel/debug/usb/usbmon/0u ] || fail usbmon
    # Keep only fields accepted by diagnostics; never emit URB data bytes.
    # Stay alive after the cap so an extra event, rather than reaching the cap,
    # is what marks the capture as truncated.
    rm -f /trace-overflow
    awk -v limit="$trace_limit" '
        $2 ~ /^[0-9]+$/ && $3 ~ /^[SCE]$/ && \
        $4 ~ /^[BCIZ][io]:[0-9]+:[0-9]+:[0-9]+$/ && \
        ($5 == "s" || $5 ~ /^-?[0-9]+(:-?[0-9]+)*$/) && \
        ($5 == "s" ? $11 : $6) ~ /^[0-9]+$/ {
            if (count < limit) {
                print "KML_URB", $2, $3, $4, $5, ($5 == "s" ? $11 : $6)
                fflush()
                count++
            } else if (!overflow) {
                overflow = 1
                print count > "/trace-overflow"
                close("/trace-overflow")
            }
        }
    ' /sys/kernel/debug/usb/usbmon/0u > /transfers &
    tracer=$!
    usleep 100000
    kill -0 "$tracer" || fail usbmon-start
fi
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
test_ethernet() {
    read -r iface mac mtu size plan < /ethernet || fail ethernet-config
    nic="/sys/class/net/$iface"
    [ "$(readlink -f "$nic/device/driver/module")" = "/sys/module/$module" ] || fail net-owner
    [ "$(cat "$nic/address")" = "$mac" ] || fail "MAC mismatch $iface"
    if [ -f "/proc/sys/net/ipv6/conf/$iface/disable_ipv6" ]; then
        echo 1 > "/proc/sys/net/ipv6/conf/$iface/disable_ipv6" || fail ipv6
    fi
    ip link set dev "$iface" mtu "$mtu" || fail mtu-set
    [ "$(cat "$nic/mtu")" = "$mtu" ] || fail mtu-check
    ip link set dev "$iface" up || fail net-up
    flags=$(cat "$nic/flags") || fail flags
    [ "$((flags & 1))" = 1 ] && [ "$(cat "$nic/carrier")" = 1 ] || fail net-carrier
    echo "KML_NET_UP $iface $mac $mtu"
    insmod /kmlcheck.ko iface="$iface" size="$size" plan="$plan" || fail ethernet-load
    result=$(cat /sys/module/kmlcheck/parameters/result) || fail ethernet-result
    rmmod kmlcheck || fail ethernet-unload
    ip link set dev "$iface" down || fail net-down
    flags=$(cat "$nic/flags") || fail flags
    [ "$((flags & 1))" = 0 ] || fail IFF_DOWN
    counts=
    for key in tx_packets rx_packets tx_bytes rx_bytes rx_dropped rx_errors tx_dropped tx_errors; do
        value=$(cat "$nic/statistics/$key") || fail "$key"
        counts="$counts $value"
    done
    echo "KML_NET_STATS$counts"
    echo "KML_LINK_CYCLE $iface"
    [ "$result" = 0 ] || fail "ethernet-check $result"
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
        if [ -f /async-cycles ]; then
            # The driver symlink can appear while probe is still waiting for I/O.
            tries=0
            while [ "$(cat "/sys/module/$module/parameters/audit")" != armed ]; do
                tries=$((tries + 1))
                [ "$tries" -lt 100 ] || fail async-arm
                usleep 50000
            done
        fi
        if [ -f /usb-ready-path ]; then
            read -r ready < /usb-ready-path || fail usb-ready-config
            tries=0
            while ! { [ -e "$ready" ] && bound; }; do
                tries=$((tries + 1))
                [ "$tries" -lt 150 ] || fail "USB readiness $ready"
                usleep 100000
            done
        fi
        echo KML_USB_BOUND
        if [ -f /usb-ready-path ]; then echo "KML_USB_READY_PATH $ready"; fi
        if [ -f /ethernet ]; then test_ethernet; fi
    fi
}
check_paths() {
    while read -r path; do
        test -e "$path" || fail "$path"
        echo "KML_EXISTS $path"
    done < /checks
}
async_cycles() {
    read -r total < /async-cycles || fail async-config
    cycle=1
    while [ "$cycle" -le "$total" ]; do
        if [ "$cycle" -gt 1 ]; then
            load_module "$module"
            grep -q "^$module " /proc/modules || fail async-module
            echo "KML_ASYNC_NEXT $cycle"
        fi
        wait_for_usb
        check_paths
        echo KML_USB_REMOVE
        tries=0
        while find_usb; do
            tries=$((tries + 1))
            [ "$tries" -lt 100 ] || fail async-disconnect
            usleep 50000
        done
        echo KML_USB_ABSENT
        tries=0
        while :; do
            audit=$(cat "/sys/module/$module/parameters/audit") || fail async-audit
            [ "$audit" != armed ] && [ "$audit" != pending ] && break
            tries=$((tries + 1))
            [ "$tries" -lt 100 ] || fail async-drain
            usleep 50000
        done
        echo "KML_ASYNC_AUDIT $cycle $audit"
        rmmod "$module" || fail async-unload
        [ ! -d "/sys/module/$module" ] || fail async-module-leak
        if grep -q "^$module " /proc/modules; then fail async-still-loaded; fi
        echo "KML_UNLOADED $cycle"
        cycle=$((cycle + 1))
    done
}
if [ -f /usb-check ]; then
    read -r vidpid module require_bound replug < /usb-check || fail usb-config
    echo KML_USB_READY
    if [ -f /wait-hotplug ]; then
        # Start the enumeration timer only after the host completes device_add.
        read -r response || fail hotplug-input
        [ "$response" = plugged ] || fail hotplug-response
    fi
    if [ -f /async-cycles ]; then async_cycles; else wait_for_usb; fi
    if [ "$replug" = 1 ] && [ ! -f /async-cycles ]; then
        echo KML_USB_REMOVE
        tries=0
        while find_usb; do
            tries=$((tries + 1))
            [ "$tries" -lt 100 ] || fail usb-disconnect
            usleep 100000
        done
        if [ -f /ethernet ]; then
            [ ! -e "$nic" ] || fail "interface still registered $iface"
            echo "KML_NET_REMOVED $iface"
        fi
        echo KML_USB_ABSENT
        wait_for_usb
    fi
fi
if [ ! -f /async-cycles ]; then check_paths; fi
if [ -f /wifi.sh ]; then
    . /wifi.sh || fail wifi-lab
elif [ -f /station-profile ]; then
    . /station.sh || fail wifi-station
fi
if [ ! -f /ethernet ] && read -r iface < /interface; then
    ip link set dev "$iface" up || fail link-up
    ip link show dev "$iface" || fail link-show
    flags=$(cat "/sys/class/net/$iface/flags") || fail flags
    [ "$((flags & 1))" = 1 ] || fail IFF_UP
    ip link set dev "$iface" down || fail link-down
    flags=$(cat "/sys/class/net/$iface/flags") || fail flags
    [ "$((flags & 1))" = 0 ] || fail IFF_DOWN
    echo "KML_LINK_CYCLE $iface"
fi
if [ -f /trace-usb ]; then
    usleep 150000
    stop_trace
    [ -s /transfers ] || fail usbmon-empty
    echo KML_TRACE_DONE
fi
if [ -f /scan-leaks ]; then
    # Allow objects allocated by the test to reach the kernel's minimum age.
    sleep 6
    echo scan > "$leak" || fail kmemleak-scan
    cat "$leak" > /leaks || fail kmemleak-read
    if [ -s /leaks ]; then
        head -n 100 /leaks
        fail kmemleak-found
    fi
    echo KML_KMEMLEAK_CLEAN
fi
echo KML_CHECKS_DONE
poweroff -f
