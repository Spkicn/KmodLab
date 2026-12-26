#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
# Sourced by guest init only. Both radios are simulated inside one disposable VM.
[ "$$" = 1 ] && [ -f /wifi.sh ] || exit 1
mkdir -p /run /var/run /tmp /etc || fail wifi-directories
cat > /ap.conf <<'EOF'
interface=wlan0
driver=nl80211
ssid=KmodLab
hw_mode=g
channel=1
auth_algs=1
EOF
if [ -f /network-key ]; then
    chmod 600 /ap.conf
    read -r psk < /network-key || fail wifi-key
    {
        echo wpa=2
        echo wpa_key_mgmt=WPA-PSK
        echo rsn_pairwise=CCMP
        echo "wpa_psk=$psk"
    } >> /ap.conf
    unset psk
fi
cat > /dhcp.conf <<'EOF'
interface wlan0
start 192.0.2.2
end 192.0.2.2
max_leases 1
lease_file /leases
pidfile /dhcp.pid
option subnet 255.255.255.0
option router 192.0.2.1
EOF
touch /leases
for iface in wlan0 wlan1; do
    [ "$(readlink -f "/sys/class/net/$iface/device/driver/module")" = /sys/module/mac80211_hwsim ] ||
        fail "wifi-radio $iface"
done
unshare -n sleep 600 &
peer=$!
sta() { nsenter -t "$peer" -n -- "$@"; }
tries=0
while [ "$(readlink /proc/$peer/ns/net)" = "$(readlink /proc/1/ns/net)" ]; do
    tries=$((tries + 1))
    [ "$tries" -lt 50 ] || fail wifi-namespace
    usleep 50000
done
iw phy phy1 set netns "$peer" || fail wifi-move
sta ip link set wlan1 up || fail wifi-station
if ip link show wlan1 >/dev/null 2>&1 || sta ip link show wlan0 >/dev/null 2>&1; then
    fail wifi-isolation
fi
echo KML_WIFI_ISOLATED
hostapd /ap.conf >/ap.log 2>&1 &
ap_pid=$!
tries=0
while ! grep -q AP-ENABLED /ap.log; do
    tries=$((tries + 1))
    if ! kill -0 "$ap_pid" 2>/dev/null || [ "$tries" -ge 100 ]; then
        [ -f /network-key ] || cat /ap.log
        fail wifi-ap
    fi
    usleep 100000
done
ip addr add 192.0.2.1/24 dev wlan0 || fail wifi-ap-address
if [ ! -f /wifi-no-dhcp ]; then
    udhcpd -f -a 100 /dhcp.conf &
    dhcp_pid=$!
fi
echo KML_WIFI_AP
if [ -f /throughput ]; then
    nc -l -p 39113 < /fixture >/dev/null &
fi
if [ -f /upload ]; then
    # Send the receipt only after checking the entire fixed-size message.
    mkfifo /received || fail wifi-upload-fifo
    (
        head -c 1048576 < /received > /incoming
        if cmp -s /fixture /incoming; then
            echo KML-OK
        else
            echo KML-NO
        fi
    ) | nc -l -p 39114 > /received &
fi
. /station.sh || fail wifi-station
if [ -n "$dhcp_pid" ]; then kill "$dhcp_pid"; fi
kill "$ap_pid" "$peer"
