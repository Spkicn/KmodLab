#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
# Sourced by guest init after the lab AP or the selected USB device is ready.
[ "$$" = 1 ] && [ -f /station.sh ] || exit 1
if [ -f /station-profile ]; then
    sta() { "$@"; }
    {
        IFS= read -r ssid && read -r bssid && read -r frequency && read -r target
    } < /station-profile || fail wifi-profile
    mkdir -p /run /var/run /tmp /etc || fail wifi-directories
    tries=0
    station=
    while [ -z "$station" ]; do
        find_usb && bound || fail wifi-ownership
        parent=$(readlink -f "$dev") || fail wifi-device
        for path in /sys/class/net/*; do
            [ -e "$path/phy80211" ] || continue
            case "$(readlink -f "$path/device")" in
                "$parent"/*) ;;
                *) continue ;;
            esac
            [ "$(readlink -f "$path/device/driver/module")" = "/sys/module/$module" ] || continue
            name=$(basename "$path")
            iw dev "$name" info | grep -q 'type managed$' || continue
            [ -z "$station" ] || fail wifi-ambiguous
            station=$name
        done
        tries=$((tries + 1))
        [ "$tries" -lt 150 ] || fail wifi-no-station
        [ -n "$station" ] || usleep 100000
    done
    ip link set "$station" up || fail wifi-station
    active_station=$station
    echo KML_WIFI_OWNED
else
    station=wlan1
    ssid=KmodLab
    frequency=2412
    target=192.0.2.1
    bssid=$(cat /sys/class/net/wlan0/address) || fail wifi-bssid
fi

# Keep scan output in guest RAM. Match name and security within one BSS record.
sta timeout 15 iw dev "$station" scan freq "$frequency" > /scan 2>/dev/null || fail wifi-scan
wpa=0
if [ -f /network-key ]; then wpa=1; fi
awk -v wpa="$wpa" -v id="$bssid" -v ssid="$ssid" -v freq="$frequency" '
    /^BSS / { selected = (substr($2,1,17) == id); if (selected) matches++; next }
    !selected { next }
    $1 == "freq:" && $2 == freq { channel=1 }
    $1 == "SSID:" { sub(/^[ \t]*SSID: /, ""); if ("x" $0 == "x" ssid) name=1 }
    $1 == "capability:" { capability=1; if (/Privacy/) secure=1 }
    $1 == "RSN:" { rsn=1; secure=1 }
    $1 == "WPA:" { secure=1 }
    END { exit !(matches == 1 && channel && name && capability && (wpa ? rsn : !secure)) }
' /scan || fail wifi-ap-security
echo KML_WIFI_SCAN
if [ "$wpa" = 1 ]; then
    umask 077
    read -r psk < /network-key || fail wifi-key
    cat > /station.conf <<EOF
ctrl_interface=/run/wpa
p2p_disabled=1
network={
    ssid="$ssid"
    bssid=$bssid
    scan_freq=$frequency
    freq_list=$frequency
    proto=RSN
    key_mgmt=WPA-PSK
    pairwise=CCMP
    group=CCMP
    psk=$psk
}
EOF
    unset psk
    rm -f /network-key
    sta wpa_supplicant -Dnl80211 -i "$station" -c /station.conf >/wpa.log 2>&1 &
    supplicant=$!
    tries=0
    while :; do
        kill -0 "$supplicant" 2>/dev/null || fail wifi-supplicant
        if sta wpa_cli -p /run/wpa -i "$station" status >/state 2>/dev/null &&
            grep -Fxq wpa_state=COMPLETED /state; then break; fi
        tries=$((tries + 1))
        [ "$tries" -lt 150 ] || fail wifi-wpa2-timeout
        usleep 100000
    done
    grep -Fxq "bssid=$bssid" /state && grep -Fxq key_mgmt=WPA2-PSK /state &&
        grep -Fxq pairwise_cipher=CCMP /state && grep -Fxq group_cipher=CCMP /state || fail wifi-wpa2-mode
    rm -f /station.conf
    echo KML_WIFI_WPA2
else
    sta timeout 15 iw dev "$station" connect -w "$ssid" "$frequency" "$bssid" >/dev/null 2>&1 || fail wifi-association
fi
linked() {
    sta iw dev "$station" link > /link &&
        grep -Fq "Connected to $bssid" /link &&
        grep -Eq "^[[:space:]]*freq: $frequency([.]0)?$" /link &&
        sed -n 's/^[[:space:]]*SSID: //p' /link | grep -Fxq "$ssid"
}
linked || fail wifi-association
echo KML_WIFI_ASSOCIATED

cat > /lease.sh <<'EOF'
#!/bin/sh
[ "$1" = bound ] || exit 0
[ "$subnet" = 255.255.255.0 ] || exit 1
if [ ! -f /station-profile ]; then
    [ "$interface" = wlan1 ] && [ "$ip" = 192.0.2.2 ] && [ "$serverid" = 192.0.2.1 ] || exit 1
fi
ip addr add "$ip/24" dev "$interface" && echo "$ip" > /lease-ok
EOF
chmod +x /lease.sh
sta udhcpc -i "$station" -s /lease.sh -n -q -t 4 -T 2 >/dhcp.log 2>&1 || fail wifi-dhcp
read -r address < /lease-ok || fail wifi-lease
[ "$address" != "$target" ] || fail wifi-self
echo KML_WIFI_DHCP
route_ok() {
    sta ip route get "$target" | awk -v iface="$station" -v src="$address" '
        NR == 1 && $2 == "dev" && $3 == iface {
            for (i=4; i<NF; i++) if ($i == "src" && $(i+1) == src) ok=1
        }
        END { exit !ok }
    '
}
route_ok || fail wifi-route
sta ping -I "$station" -c 3 -s 1472 -w 10 "$target" >/ping.log 2>&1 || fail wifi-ping
grep -q '^3 packets transmitted, 3 packets received, 0% packet loss' /ping.log || fail wifi-ping
if [ -f /station-profile ]; then
    awk -v peer="$target:" '$1==1480 && $4==peer && $5 ~ /^seq=[012]$/ {print "KML_ECHO " substr($5,5)}' /ping.log
else
    cat /ping.log
fi
echo KML_WIFI_PING

if [ -f /throughput ]; then
    linked && route_ok || fail wifi-path
    # Refuse another active non-loopback interface in the station namespace.
    sta ip -o link show up | awk -v nic="$station:" '
        $2 != "lo:" && $2 != nic { bad=1 }
        $2 == nic { found=1 }
        END { exit !(found && !bad) }
    ' || fail wifi-extra-interface
    read -r digest < /throughput || fail wifi-digest
    ticks() { awk '{printf "%.0f\n", $1 * 100}' /proc/uptime; }
    # Hold stdin open until the peer closes its side of the stream.
    mkfifo /transfer-in || fail wifi-fifo
    exec 9<> /transfer-in
    begin=$(ticks)
    set -o pipefail
    sta timeout 25 nc -w 20 "$target" 39113 </transfer-in 2>/dev/null |
        head -c 1048577 > /payload || fail wifi-transfer
    set +o pipefail
    exec 9>&-
    elapsed=$(( $(ticks) - begin ))
    [ "$elapsed" -gt 0 ] || fail wifi-clock
    count=$(wc -c < /payload)
    [ "$count" -eq 1048576 ] || fail "wifi-length $count"
    echo "$digest  /payload" | sha256sum -c - >/dev/null 2>&1 || fail wifi-payload
    linked && route_ok || fail wifi-path
    echo "KML_TRANSFER 1048576 $elapsed"
    if [ -f /upload ]; then
        # Keep the sending stream open while the peer verifies all bytes.
        exec 9<> /transfer-in
        begin=$(ticks)
        timeout 25 cat /upload >&9 &
        writer=$!
        sta timeout 25 nc -w 20 "$target" 39114 </transfer-in 2>/dev/null |
            head -c 8 > /receipt
        exec 9>&-
        elapsed=$(( $(ticks) - begin ))
        printf 'KML-OK\n' > /expected-receipt
        if ! cmp -s /receipt /expected-receipt; then
            kill "$writer" 2>/dev/null
            fail wifi-upload-receipt
        fi
        wait "$writer" || fail wifi-upload-send
        [ "$elapsed" -gt 0 ] || fail wifi-upload-clock
        linked && route_ok || fail wifi-upload-path
        echo "KML_UPLOAD 1048576 $elapsed"
    fi
fi
if [ "$wpa" = 1 ]; then
    sta wpa_cli -p /run/wpa -i "$station" terminate >/dev/null || fail wifi-terminate
    wait "$supplicant" || fail wifi-terminate
    supplicant=
else
    sta iw dev "$station" disconnect || fail wifi-disconnect
fi
sta iw dev "$station" link | grep -q 'Not connected' || fail wifi-still-connected
echo KML_WIFI_DISCONNECTED
if [ -f /station-profile ]; then ip link set "$station" down || fail wifi-down; fi
